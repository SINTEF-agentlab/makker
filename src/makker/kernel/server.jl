# Julia kernel server (standard library only). Shipped as a resource and run as
#   julia [flags] server.jl <control_port> [file...]      with env JK_TOKEN set
# Each file is included into the session before the handshake.
#
# One loopback TCP connection carries the whole protocol as length-prefixed
# frames: an ASCII header line "TYPE [args...] NBYTES\n" followed by exactly
# NBYTES raw payload bytes. No payload ever travels as a bare line, so frame
# size is unbounded and binary-safe in both directions.
#
#   Julia -> parent:  RDY <token> 0              handshake
#                     OUT <stdout|stderr> <n>    live output bytes
#                     INT <id> 0                 eval <id> has been interrupted
#                     RES <id> <ok|err|int> <n>  one result per eval
#   parent -> Julia:  EXE <id> <n>               code to evaluate
#                     INT <id> 0                 interrupt eval <id>, if it runs
#
# stdout/stderr are captured *in this process*: the fds are redirected to pipes
# (fd-level via dup2, so output written by C libraries is included) and pump
# tasks forward the bytes as OUT frames. After each eval the server writes a
# MARKER to both streams and sends RES only once the pumps have forwarded
# everything before it, so a result frame is always preceded by all the output
# its eval produced — ordering comes from TCP itself and the parent never has
# to stitch separate streams back together. The process's real stdout/stderr
# (the pipes the parent owns) carry only pre-handshake boot noise.
#
# Threading: the parent launches Julia with two interactive threads (`-t N,2`).
# The first has the root task, this eval loop; the second runs nothing until code in
# the session takes it for tasks that must answer while an eval computes (Makker's
# live figures), see `KernelThreads`. The pumps and the control reader run on the
# default pool, the event loop on a thread of its own (from Julia 1.12). SIGINT ->
# InterruptException is delivered on the root task's thread, so a pump can never
# swallow an interrupt meant for the eval (its own sigatomic windows would otherwise
# eat it).
#
# Interrupts: SIGINT raises the exception in whichever task is running on that
# thread when it arrives. While the eval computes, that is the eval. While it
# waits (a sleep, a socket, a lock), it is any task the session started there:
# a live plot server's handler, a timer. That task dies of the exception, and
# the eval never sees it. So the parent first sends INT, and the interrupter,
# a task on the root's thread, wakes the waiting eval with the exception
# itself, and tells the parent, which then sends no signal: a second exception
# would cut short the cleanup the first one began. A computing eval holds the
# thread, so the interrupter only runs once the eval yields; for that case the
# parent, told nothing, follows up with SIGINT.

using Sockets

# Known edge: the marker is matched literally, so an eval that *prints* these
# exact bytes (two RS control characters around the tag, twice) releases the
# drain one step early. Accepted: a per-eval nonce would complicate the
# signal-atomic hold-back in the pumps for a collision no real output hits.
const MARKER = codeunits("\x1e\x1eJK-EVAL-DONE\x1e\x1e")

# How many trailing bytes of `tail` could be the start of a marker. Only those
# wait for the next chunk; everything before them is output and goes out now.
function marker_prefix(tail)
    for k in min(length(tail), length(MARKER) - 1):-1:1
        view(tail, length(tail)-k+1:length(tail)) == view(MARKER, 1:k) && return k
    end
    return 0
end

# Keep the process's original stdio objects alive. After the redirect nothing
# else references them, and GC would finalize them — closing the inherited
# pipes the parent tails, which reads as the process dying.
const ORIG_STDOUT = stdout
const ORIG_STDERR = stderr

"""Which thread runs what, among the interactive ones. A task that any of them may run,
such as a web server's for a request, runs on the session's thread while the code there
waits, never beside it, until another thread is told to `serve`."""
module KernelThreads

# The thread that runs the tasks any interactive thread may run.
const SERVING = Threads.Atomic{Int}(1)

"Start `f` as a task on a thread. What it starts with `@async` stays there."
function on_thread(f, thread)
    task = Task(f)
    task.sticky = true
    ccall(:jl_set_task_tid, Cint, (Any, Cint), task, thread - 1)
    return schedule(task)
end

wake(thread) = ccall(:jl_wakeup_thread, Cvoid, (Int16,), thread - 1)

"""Keep this thread, running no other task on it, until `ready()`. It sleeps as any
thread without work does, in Julia's scheduler, which is told of no task but this one.
What makes it ready must `wake` the thread. An interrupt gets through.

For a task that any interactive thread may run, Julia 1.13 wakes one of them only. When
that is this one, it wakes the one that serves."""
function keep_until(ready)
    this = current_task()
    function next(_)
        ready() && return this
        SERVING[] == Threads.threadid() || Base.checktaskempty() || wake(SERVING[])
        return nothing
    end
    ccall(:jl_task_get_next, Any, (Any, Any, Any), next, nothing, () -> !ready())
    return
end

others() = filter(!=(Threads.threadid()), Threads.threadpooltids(:interactive))

"""Have the other interactive threads run nothing until they are to `serve`, but what was
put on that very thread. Polyester, with which many packages thread their loops, has a
worker on every thread from the second on, and its loops wait for them."""
rest_others() = for thread in others()
    on_thread(thread) do
        queue = Base.workqueue_for(thread)
        while SERVING[] != thread
            keep_until(() -> SERVING[] == thread || !isempty(queue))
            isempty(queue) || yield()  # this task is in the queue then, so no other is looked for
        end
    end
end

function serve(thread)
    SERVING[] = thread
    wake(thread)
end

end # module

# Render an error like the REPL: the message, then a backtrace whose giant
# specialized type signatures are depth-limited to `{…}`. A deeply specialized
# frame's argument types can otherwise print to tens of kilobytes;
# `:stacktrace_types_limited` is the same IOContext key the REPL uses, so this
# reuses Julia's own machinery.
function format_error(e, bt)
    try
        frames = Base.stacktrace(bt)
        # Drop the server/boot plumbing below the user's top-level eval (`none`, as
        # is the file of the functions that evals define).
        evaluated(sf) = sf.file in (:none, Symbol("./none"))
        cut = findfirst(sf -> evaluated(sf) && sf.func === Symbol("top-level scope"), frames)
        cut === nothing && (cut = findlast(evaluated, frames))
        cut === nothing || (frames = frames[1:cut])
        return sprint(Base.showerror, e, frames;
                      context = (:stacktrace_types_limited => Ref(false),
                                 :limit => true, :displaysize => (40, 120)))
    catch
        # Error formatting must never break the eval loop; fall back to the message.
        return try
            sprint(showerror, e)
        catch
            string(typeof(e), " (could not be displayed)")
        end
    end
end

# Byte cap on a result payload (a value's repr, or an error), the size the parent
# keeps of an eval's printed output, so a long value reaches the caller as long
# output does: whole up to this, then its start and end.
const PAYLOAD_CAP = 512 * 1024

function cap_payload(s::AbstractString)
    sizeof(s) <= PAYLOAD_CAP && return s
    # A value's repr starts with its type and an error ends with where it was
    # thrown, so keep both ends, at character boundaries, and drop the middle.
    head = SubString(s, 1, thisind(s, PAYLOAD_CAP ÷ 4))
    tail = SubString(s, nextind(s, thisind(s, sizeof(s) - 3 * PAYLOAD_CAP ÷ 4)))
    dropped = sizeof(s) - sizeof(head) - sizeof(tail)
    return string(head, "\n… (", dropped, " bytes omitted) …\n", tail)
end

Base.exit_on_sigint(false)   # SIGINT -> InterruptException instead of process exit

# What code in the session asks to have called after each eval, before the
# eval's output is closed: `push!(AFTER_EVAL, f)`, and `f` is given the eval's
# value (`nothing` for one without a value, and for one that threw). It is how
# a figure the code ends with is shown, as a notebook does at the end of a cell.
# A hook that throws says so in the eval's output; an interrupt ends the eval.
const AFTER_EVAL = Any[]

# How an eval's parsed code runs. Code in the session that must see each statement
# before it runs puts its own function here (Makker's live figures do), and one for how a
# function of `AFTER_EVAL` runs.
const RUN_CODE = Ref{Any}(code -> Core.eval(Main, code))
const RUN_HOOK = Ref{Any}((hook, val) -> hook(val))

function after_eval(val)
    for hook in copy(AFTER_EVAL)
        try
            Base.invokelatest(RUN_HOOK[], hook, val)
        catch e
            e isa InterruptException && rethrow()
            println(stderr, "After the evaluation: ", sprint(showerror, e))
        end
    end
end

# Interrupt `task`, which waits or is queued to run: it goes on with the exception.
# `false` when another thread is waking it right now and would schedule it a second
# time; it is queued to run in a moment. Called on the task's own thread, so the task
# is not running. Reads scheduler internals: if they are not as expected, `nothing`.
# Like Julia's own handling of an exception in `wait`, taking the task off a condition
# takes no lock. The queue of tasks to run is one that other threads add to, so that
# one is locked. The parent's SIGINT may arrive meanwhile: it must not leave the task in
# no queue at all, and has nothing to add.
function interrupt_task(task::Task)
    done = missing
    while done === missing
        try
            Base.disable_sigint() do
                done = nothing
                queue, runs_next = task.queue, Base.workqueue_for(Threads.threadid())
                queue === nothing && return done = false
                queue === runs_next.queue && Base.list_deletefirst!(runs_next, task)
                schedule(task, InterruptException(); error = true)
                done = true
            end
        catch
        end
    end
    return done
end

# The task that interrupts a waiting eval (see `interrupter` below).
const INTERRUPTER = Ref{Task}()

# Distributed workers compute in processes of their own, which an interrupt of
# the eval does not reach (the parent's SIGINT goes to the whole process group
# for that reason). Interrupt them too, so an interrupted ensemble stops instead
# of running on. Only where that is a signal: on Windows, Distributed
# terminates the worker instead. Whether no worker is left out.
const DISTRIBUTED = Base.PkgId(Base.UUID("8ba89e20-285c-5b6f-9357-94700520ee1b"), "Distributed")

function interrupt_workers()
    dist = get(Base.loaded_modules, DISTRIBUTED, nothing)
    dist === nothing && return true
    try
        Base.invokelatest(dist.nprocs) > 1 || return true
        Sys.iswindows() && return false
        Base.invokelatest(dist.interrupt)
        return true
    catch
        return false
    end
end

# A process started from a system image comes up with `Base.pkgorigins` empty,
# so `pathof`, `pkgdir` and `pkgversion` answer `nothing` for every baked
# package -- and code that locates its own scripts or resources through them
# breaks in ways that look nothing like the cause (measured: every tool in one
# capability-backed stack failing with `dirname(::Nothing)`). The sources are still on disk and
# `locate_package` still finds them, so rebuild the table once at boot. A
# normal start has origins already (the stdlibs at least) and skips this;
# packages loaded later are registered by Julia's own loading code as usual.
try
    if isempty(Base.pkgorigins)
        for (pkgid, _) in Base.loaded_modules
            pkgid.uuid === nothing && continue
            path = Base.locate_package(pkgid)
            path === nothing && continue
            origin = get!(Base.PkgOrigin, Base.pkgorigins, pkgid)
            origin.path = path
            try
                project = joinpath(dirname(dirname(path)), "Project.toml")
                if isfile(project)
                    v = get(Base.parsed_toml(project), "version", nothing)
                    v isa AbstractString && (origin.version = VersionNumber(v))
                end
            catch
            end
        end
    end
catch
end


"REPL-style text/plain repr; \"\" for nothing so the parent can omit it."
function value_repr(val)
    val === nothing && return ""
    # `invokelatest` so a `show` method defined later in the session (a newer world
    # age than this function) is honoured instead of a stale default repr.
    try
        return sprint(io -> Base.invokelatest(show,
            IOContext(io, :limit => true, :compact => false), MIME("text/plain"), val))
    catch
    end
    try
        return Base.invokelatest(string, val)
    catch
    end
    # Neither show nor string worked (e.g. an object with no text form). The type
    # is always printable and tells the caller what it got.
    return try
        string("<", typeof(val), ": value cannot be displayed as text>")
    catch
        "<value cannot be displayed as text>"
    end
end

# Code runs as it does at the Julia prompt, where a loop at top level assigns to
# the session's variables. This is `REPL.softscope`, without loading REPL.
function softscope(ex)
    ex isa Expr || return ex
    h = ex.head
    h === :toplevel && return Expr(h, map(softscope, ex.args)...)
    h in (:meta, :import, :using, :export, :module, :error, :incomplete, :thunk) && return ex
    h === :global && all(x -> x isa Symbol, ex.args) && return ex
    return Expr(:block, Expr(:softscope, true), ex)
end

# As at the prompt, code that ends with a semicolon (a comment after it aside)
# has no value to show. This is `REPL.ends_with_semicolon`, without loading REPL.
function ends_with_semicolon(code)
    semi = false
    for tok in Base.JuliaSyntax.Tokenize.tokenize(code)
        k = Base.JuliaSyntax.kind(tok)
        k in Base.JuliaSyntax.KSet"Whitespace NewlineWs Comment EndMarker" && continue
        semi = k == Base.JuliaSyntax.K";"
    end
    return semi
end

function main()
    port = parse(Int, ARGS[1])
    token = get(ENV, "JK_TOKEN", "")
    ctrl = connect(ip"127.0.0.1", port)
    # One frame = one write below; without this, a small frame after another
    # unacknowledged one would stall on Nagle + delayed ACK (~40 ms per eval).
    Sockets.nagle(ctrl, false)

    wlock = ReentrantLock()
    function sendframe(kind::AbstractString, args, body)
        bytes = body isa AbstractVector{UInt8} ? body : Vector{UInt8}(codeunits(body))
        head = isempty(args) ? string(kind, " ", length(bytes), "\n") :
               string(kind, " ", join(args, " "), " ", length(bytes), "\n")
        msg = Vector{UInt8}(codeunits(head))
        append!(msg, bytes)
        lock(wlock) do
            write(ctrl, msg)
            flush(ctrl)
        end
    end

    # The event loop gets a thread of its own, from Julia 1.12 on. On the root's, a line
    # that an eval prints while it computes would leave only with the next one it prints.
    isdefined(Base.Experimental, :make_io_thread) && Base.Experimental.make_io_thread()
    root = current_task()
    KernelThreads.rest_others()
    # The id of the eval the root task is running, "" between evals; and the id
    # of an eval interrupted before it started. Both are read and written only on
    # the root's thread (by the root task and the interrupter), so need no lock.
    evaluating = Ref("")
    cancelled = Ref("")
    # Whether an eval is running, for the control reader on another thread.
    computing = Threads.Atomic{Bool}(false)
    # An EXE as "id\ncode": a Channel{String} is already compiled into Julia's
    # system image, where a channel of tuples took a tenth of a second to compile.
    requests = Channel{String}(Inf)
    interrupts = Channel{String}(Inf)

    # The control reader, on the default pool, so that an INT is read while the
    # eval it targets runs. Unknown frames are skipped whole, body included.
    function read_control()
        try
            while true
                head = readline(ctrl)
                if head == ""
                    eof(ctrl) && break             # parent closed the control socket
                    continue
                end
                parts = split(head)
                length(parts) == 3 || continue
                id = String(parts[2])
                body = read(ctrl, parse(Int, parts[3]))
                if parts[1] == "EXE"
                    put!(requests, string(id, "\n", String(body)))
                elseif parts[1] == "INT"
                    put!(interrupts, id)
                end
            end
        catch
            # A torn connection ends the session as an EOF does.
        finally
            close(requests)
            close(interrupts)
            # The parent has gone, so nobody will read this eval's result or can
            # interrupt it: end the process now rather than when the code ends,
            # which for a simulation can be hours. `_exit` works from this thread
            # while the eval's thread computes, where `exit` would wait for it.
            # Before Julia 1.12 the EOF is only seen once the eval yields (printing
            # does): the event loop, which serves the socket, has no thread of its own.
            computing[] && ccall(:_exit, Cvoid, (Cint,), 0)
        end
    end

    # The interrupter: `@async` keeps it on the root's thread, so it runs only
    # while the eval yields, and `evaluating` cannot change under it. If the eval's
    # state cannot be read, this leaves it to the parent's SIGINT follow-up.
    function interrupter()
        while true
            try
                id = take!(interrupts)
                if evaluating[] != id
                    cancelled[] = id                   # not started yet, or finished
                    continue
                end
                while evaluating[] == id
                    done = interrupt_task(root)
                    done === true && interrupt_workers() && sendframe("INT", (id,), UInt8[])
                    done === false || break
                    yield()
                end
            catch e
                isopen(interrupts) || break            # closed: the parent went away
                # A SIGINT that landed here was meant for the eval.
                e isa InterruptException && evaluating[] != "" && interrupt_task(root)
            end
        end
    end

    drained = Dict("stdout" => Channel{Nothing}(Inf), "stderr" => Channel{Nothing}(Inf))
    function pump(p::Pipe, stream::String)
        tail = UInt8[]
        finished = false
        while !finished
            try
                chunk = readavailable(p)
                if isempty(chunk)
                    finished = true
                else
                    # Bookkeeping is signal-atomic so a marker is never half
                    # consumed; a stray InterruptException lands between reads.
                    Base.disable_sigint() do
                        append!(tail, chunk)
                        while (r = findfirst(MARKER, tail)) !== nothing
                            first(r) > 1 && sendframe("OUT", (stream,), tail[1:first(r)-1])
                            deleteat!(tail, 1:last(r))
                            put!(drained[stream], nothing)
                        end
                        n = length(tail) - marker_prefix(tail)
                        if n > 0
                            sendframe("OUT", (stream,), tail[1:n])
                            deleteat!(tail, 1:n)
                        end
                    end
                end
            catch e
                e isa InterruptException || rethrow()
            end
        end
    end

    # Close the eval's output: push everything (including C stdio buffers) into
    # the pipes, then wait until the pumps have forwarded up to the markers.
    function drain()
        flush(stdout); flush(stderr); Libc.flush_cstdio()
        write(stdout, MARKER); flush(stdout)
        write(stderr, MARKER); flush(stderr)
        take!(drained["stdout"]); take!(drained["stderr"])
    end

    # Compile the tasks now, before RDY. Compiled on first use instead, they held
    # up the first eval by most of a second (the reader shares one thread with the
    # pumps), and a SIGINT sent in that window found the eval not yet started and
    # was dropped as stray.
    precompile(read_control, ())
    precompile(interrupter, ())
    precompile(pump, (Pipe, String))
    precompile(drain, ())

    # What the parent wants in the session from its start: the files it named
    # after the port. One that fails says so in the startup log and is left out.
    for file in ARGS[2:end]
        try
            Base.include(Main, file)
        catch e
            println(stderr, "Could not load ", file, ": ", sprint(showerror, e))
        end
    end

    sendframe("RDY", (token,), UInt8[])

    # fd-level capture: from here on, everything written to fd 1/2 (by Julia or
    # by C code) lands in these pipes and is forwarded by the pumps.
    pout = Pipe(); perr = Pipe()
    redirect_stdout(pout); redirect_stderr(perr)
    # `display` writes text to the stream Julia started with, which only the
    # startup log reads. Make it the eval's output.
    shows = Base.Multimedia.displays
    map!(d -> d isa TextDisplay ? TextDisplay(stdout) : d, shows, shows)

    # The reader first: the pumps share its thread.
    Threads.@spawn read_control()
    INTERRUPTER[] = @async interrupter()
    Threads.@spawn pump(pout, "stdout")
    Threads.@spawn pump(perr, "stderr")

    while true
        local id, code
        try
            request = take!(requests)
            cut = findfirst('\n', request)::Int
            id = request[1:prevind(request, cut)]
            code = request[nextind(request, cut):end]
        catch e
            e isa InterruptException && continue   # stray interrupt between evals
            break                                  # closed: the parent went away
        end

        status = "ok"
        payload = ""
        try
            # An INT that came before its eval started cancels it outright.
            cancelled[] == id && throw(InterruptException())
            evaluating[] = id
            computing[] = true
            val = nothing
            try
                # Without a source path, as at the prompt: `include("foo.jl")`
                # looks in the working directory (the workspace), also from code
                # the eval parses itself, not next to this server's own file.
                val = task_local_storage(:SOURCE_PATH, nothing) do
                    Base.invokelatest(RUN_CODE[], softscope(Meta.parseall(code)))
                end
                val !== nothing && ends_with_semicolon(code) && (val = nothing)
            finally
                # The hooks are part of the eval, so an interrupt reaches them.
                try
                    after_eval(val)
                finally
                    evaluating[] = ""
                    computing[] = false
                end
            end
            payload = value_repr(val)
        catch e
            if e isa InterruptException
                status = "int"
            else
                status = "err"
                # With the methods and names the session has by now, as `value_repr`.
                payload = Base.invokelatest(format_error, e, catch_backtrace())
            end
        end
        # Atomic w.r.t. interrupts: a late SIGINT can't tear output from result.
        # One that arrives meanwhile is deferred to the end of the block; the
        # result has gone by then, so it is dropped rather than ending the loop.
        try
            Base.disable_sigint() do
                drain()
                sendframe("RES", (id, status), cap_payload(payload))
            end
        catch e
            e isa InterruptException || rethrow()
        end
    end
end

main()
