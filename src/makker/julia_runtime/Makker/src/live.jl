"""Live figures that answer while Julia computes.

The session's code runs on Julia's first thread, the only one an interrupt reaches
(the kernel's server.jl). The live figures' own work, their server, callbacks and
redraws, runs on a thread of its own, so a slider moves while a simulation runs.

Makie is not made for two threads at once: a figure that one changes while the other
draws it loses updates or locks up. So code that uses figures takes turns with the
figures' thread, as tasks that share a thread do: that thread stands still while the
code runs, and goes on whenever the code waits for something. All other code runs
beside it. Which is which is read from the code, a statement at a time, before it
runs (`uses_figures`).

It takes Julia 1.12, for a thread that serves the event loop, and a second interactive
thread. Without them nothing here is switched on (`start!`) and live figures wait for
Julia.

This file needs the standard library only, so it is tested in a plain kernel.
"""
module MakkerLive

# The figures' thread, 0 as long as they have none of their own.
const THREAD = Ref(0)
# The task that runs the session's code.
const CODE = Ref{Task}()

# ---- threads ---------------------------------------------------------------

# How a thread is kept or woken is the kernel's to tell (`KernelThreads` in server.jl).
on_figures_thread(f) = Main.KernelThreads.on_thread(f, THREAD[])
keep_until(ready) = Main.KernelThreads.keep_until(ready)
wake(thread) = Main.KernelThreads.wake(thread)

"Run `f` on the figures' thread: its value, or the exception it threw."
function call(f)
    task = on_figures_thread(f)
    try
        return fetch(task)
    catch e
        e isa TaskFailedException || rethrow()
        throw(e.task.result)
    end
end

# ---- taking turns ----------------------------------------------------------

# What makes the figures' thread stand still: `:asked` until its own task lets go of
# the thread, `:held` while it stands, `:over` when it may go on.
mutable struct Hold
    @atomic state::Symbol
    since::UInt64  # when it came to be asked, then held
end
const HOLD = Ref(Hold(:over, 0))

# Whether the statement that runs takes turns.
const TURNS = Ref(false)
# Whether one of this eval has.
const TOOK_TURNS = Ref(false)

# How many nanoseconds the code waits for its turn: for as long as it takes, but once the
# eval is interrupted, what is left of it and what runs after it gives up soon. A callback
# that never ends would hold it up until the whole session is restarted. Whole numbers: an
# interrupt caught in `share` left another number in place of 0.5 (Julia 1.13, Apple Silicon).
const EVER, A_WHILE, MOMENT = typemax(Int), 500_000_000, 500_000
const PATIENCE = Ref(EVER)
hurry() = PATIENCE[] = min(PATIENCE[], A_WHILE)
give_up() = PATIENCE[] = min(PATIENCE[], MOMENT)

is_held() = (@atomic HOLD[].state) === :held

"Whether the turn began so lately that the figures need not have one yet."
is_fresh() = is_held() && time_ns() - HOLD[].since < 10_000_000

# A signal that arrives in one of these two would leave a thread to wait for ever.

"Ask the figures' thread to stand still, once the task it runs waits or ends."
ask() = Base.disable_sigint() do
    (@atomic HOLD[].state) === :over || return
    this = HOLD[] = Hold(:asked, time_ns())
    on_figures_thread() do
        this.since = time_ns()
        (@atomicreplace this.state :asked => :held).success || return
        wake(Threads.threadid(CODE[]))
        keep_until(() -> (@atomic this.state) !== :held)
    end
    return
end

"Let the figures' thread go on."
let_go() = Base.disable_sigint() do
    (@atomicswap HOLD[].state = :over) === :over || wake(THREAD[])
    return
end

"Whether what runs from here on takes turns with the figures, or runs beside them."
function take_turns(turns::Bool)
    (THREAD[] == 0 || turns === TURNS[] && (is_held() || !turns)) && return
    TURNS[] = turns
    turns && (TOOK_TURNS[] = true)
    if !turns
        let_go()
    elseif PATIENCE[] == EVER
        yield()  # it goes on when it has the turn, see `share`
    else
        # Not that way: the interrupt may still be in the queue, and would end this too.
        ask()
        soon(is_held, PATIENCE[]) || (give_up(); let_go())
    end
    return
end

"""Decide what runs next on the session's thread, whenever its code waits or is done.
Other tasks there always take turns with the figures: a timer or a hover label that
the code started may well draw. While nothing runs here the figures go on."""
function share()
    code, interrupter = CODE[], Main.INTERRUPTER[]
    queue = Base.workqueue_for(Threads.threadid())
    is_queued(task) = task.queue === queue.queue
    # How long to wait for the turn that the code needs, or that others here do.
    patience() = !is_queued(code) ? EVER : TURNS[] ? PATIENCE[] : MOMENT
    settled() = is_held() || is_queued(interrupter)
    while true
        try
            if isempty(queue) && !(is_fresh() && soon(() -> !isempty(queue)))
                let_go()
                keep_until(() -> !isempty(queue))
            elseif is_held() && !is_fresh()
                # Code that only yields is queued again at once, and shares the turn too.
                let_go()
                soon(() -> is_queued(interrupter))
            end
            # An interrupt waits for no turn.
            if is_queued(interrupter)
                run_first(interrupter, queue)
                continue
            end
            is_queued(code) && code._isexception && code.result isa InterruptException && hurry()
            others = length(queue) > is_queued(code)
            if TURNS[] || others
                ask()
                limit = patience()
                if limit == EVER
                    keep_until(() -> settled() || patience() < EVER)
                elseif !soon(settled, limit)
                    # The figures' thread is busy, perhaps for long.
                    TURNS[] && give_up()
                    let_go()
                    run_first(code, queue)
                end
                is_held() || continue
            end
            others && run_others(queue)
            TURNS[] || let_go()
            is_queued(code) && run_first(code, queue)
        catch e
            e isa InterruptException || (let_go(); rethrow())
        end
    end
end

"Whether it is ready within a moment, as when code goes on after a printed line."
function soon(ready, limit = MOMENT)
    start = time_ns()
    while time_ns() - start < limit
        ready() && return true
        ccall(:jl_cpu_pause, Cvoid, ())
        GC.safepoint()
    end
    return false
end

"""Say so when code waits long for its turn: an interrupt ends the code, not the callback
that it waits for. Runs on a thread that nobody holds up."""
function watch()
    told = HOLD[]
    while true
        sleep(1)
        this, code = HOLD[], CODE[]
        this === told && continue
        waits = TURNS[] && code.queue === Base.workqueue_for(Threads.threadid(code)).queue
        waits && (@atomic this.state) === :asked && time_ns() - this.since > 5_000_000_000 || continue
        told = this
        println(stderr, "This code uses a figure, and waits for a live figure that is still \
            computing (a callback, such as a slider's). An interrupt does not end that. If it \
            never ends, restart Julia (`reset_julia`).")
    end
end

"Run a task queued on this thread, up to its next wait, ahead of all others."
run_first(task, queue) = pass_on(queue) do tasks
    task.queue === tasks || return
    Base.list_deletefirst!(tasks, task)
    pushfirst!(tasks, current_task())
    pushfirst!(tasks, task)
end

"Run all that is queued on this thread but the session's code, each up to its next wait."
run_others(queue) = pass_on(queue) do tasks
    code = CODE[].queue === tasks
    code && Base.list_deletefirst!(tasks, CODE[])
    push!(tasks, current_task())
    code && push!(tasks, CODE[])
end

"Have the thread run the tasks that `order!` puts before this one."
function pass_on(order!, queue)
    this = current_task()
    try
        Base.disable_sigint(() -> @lock queue.lock order!(queue.queue))
        this.queue === nothing || wait()
    finally
        this.queue === nothing || Base.list_deletefirst!(queue, this)
    end
    return
end

# ---- the session's code ----------------------------------------------------

"""Run parsed code in Main as `Core.eval` does, each of its statements beside the live
figures or in turns with them."""
function run(code::Expr)
    THREAD[] == 0 && return Core.eval(Main, code)
    before = TURNS[]
    value = try
        run_statements(code)
    catch e
        e isa InterruptException && hurry()
        take_turns(before)
        rethrow()
    end
    take_turns(before)
    return value
end

function run_statements(code::Expr, line = nothing)
    value = nothing
    for statement in code.args
        if statement isa LineNumberNode
            line = statement
        elseif Meta.isexpr(statement, :toplevel)
            value = run_statements(statement, line)
        else
            value = Core.eval(Main, Expr(:toplevel, line, enter(statement)))
        end
    end
    return value
end

"""What to evaluate for `statement`, which runs next: it takes turns from here on if it
uses figures. The statements of a file it includes are each looked at in turn."""
function enter(@nospecialize(statement))
    path = included(statement)
    path === nothing || return :($(Base.include)($enter, $Main, $path))
    take_turns(Base.invokelatest(uses_figures, statement))
    return statement
end

"The path in `include(path)`, also with the scope mark the kernel puts around it."
function included(@nospecialize(ex))
    if Meta.isexpr(ex, :block, 2) && Meta.isexpr(ex.args[1], :softscope)
        ex = ex.args[2]
    end
    return Meta.isexpr(ex, :call, 2) && ex.args[1] === :include ? ex.args[2] : nothing
end

# ---- which code uses figures -----------------------------------------------

# What Makie's figures are made of. Its backends, and the extensions in which other
# packages keep their plotters, have Makie in their names.
const PARTS = (:Observables, :ComputePipeline, :GridLayoutBase, :Bonito)
const BACKENDS = (:Makie, :GLMakie, :WGLMakie, :CairoMakie)

is_figures(name::Symbol) = name in PARTS || occursin("Makie", String(name))
is_figures(m::Module) = is_figures(nameof(Base.moduleroot(m)))

# How many calls to follow within such packages, where a plotter is a call or two from
# its extension (twice that with keywords, which have a function of their own). All
# that a simulation runs would take long to read.
const CALLS = 4

"""How far to follow what a function of the module calls: all the way in the session's
code and in a package that has Makie, `calls` in another that can draw, and not at all,
-1, in the rest."""
function follow(m::Module, calls)
    root = Base.moduleroot(m)
    root === Main && return calls
    root in (Base, Core) && return -1
    (has_makie(root) || has_makie(m)) && return calls
    return can_draw(root) ? calls - 1 : -1
end

has_makie(m::Module) = any(name -> isdefined(m, name), BACKENDS)

# Whether a package can draw, of those asked about, and the names of the loaded ones
# that have Makie or an extension for it. Made again when more is loaded.
const CAN_DRAW = IdDict{Module, Bool}()
const PLOTTERS = Base.PkgId[]
const LOADED = Ref(0)

"Whether a package has Makie or an extension for it, or uses a package that has."
function can_draw(package::Module)
    loaded = copy(Base.loaded_modules)
    if LOADED[] != length(loaded)
        empty!(CAN_DRAW)
        empty!(PLOTTERS)
        extensions = [Symbol(id.name) for id in keys(loaded) if occursin("Makie", id.name)]
        extended(m) = any(name -> Base.get_extension(m, name) !== nothing, extensions)
        for (id, m) in loaded
            is_figures(m) || has_makie(m) || extended(m) || continue
            CAN_DRAW[m] = true
            push!(PLOTTERS, id)
        end
        LOADED[] = length(loaded)
    end
    return get!(CAN_DRAW, package) do
        any(id -> Base.identify_package(package, id.name) == id, PLOTTERS)
    end
end

# What has been looked into for a statement, and how many items of lists it may still look
# at: to go through a very long list would take longer than most statements do.
mutable struct Search
    const seen::IdDict{Any, Vector{Int}}
    left::Int
end
Search() = Search(IdDict{Any, Vector{Int}}(), 100_000)

"""Whether code uses figures: it names Makie, one of its objects, or something that
leads to them. When in doubt it does, which costs no more than that figures wait."""
function uses_figures(@nospecialize(ex))
    try
        return names_figures(ex, Main, Search(), CALLS, own_names(ex))
    catch e
        e isa InterruptException && rethrow()
        return true
    end
end

# What runs code that is not there to read. So may whatever the session's code calls
# with `Main`, or look a variable up in it.
const UNSEEN = (:eval, Symbol("@eval"), :evalfile, :include, :include_string)

"""Whether code names something that leads to figures. The names it gives a value of its
`own`, such as `density`, are not Makie's functions, unless it calls them."""
function names_figures(@nospecialize(ex), m::Module, search, calls, own = ())
    inside(@nospecialize(part)) = names_figures(part, m, search, calls, own)
    if ex isa Symbol
        ex in UNSEEN && return Base.moduleroot(m) in (Main, Base, Core)
        isdefined(m, ex) && !(ex in own && Base.binding_module(m, ex) !== m) || return false
        return leads_to_figures(getglobal(m, ex), search, calls)
    end
    ex isa GlobalRef && return names_figures(ex.name, ex.mod, search, calls)
    ex isa QuoteNode && return ex.value isa Expr && inside(ex.value)
    ex isa Expr || return leads_to_figures(ex, search, calls)
    head, args = ex.head, ex.args
    if head in (:import, :using)
        return any(is_figures, imported(ex))
    elseif head in (:(=), :kw) && args[1] isa Symbol
        return inside(args[2])
    elseif head === :. && length(args) == 2 && args[2] isa QuoteNode
        owner = module_named(args[1], m)
        return owner === nothing ? inside(args[1]) : names_figures(args[2].value, owner, search, calls)
    elseif included(ex) !== nothing
        return file_names_figures(included(ex), m, search, calls)
    elseif head in (:call, :.) && args[1] isa Symbol && names_figures(args[1], m, search, calls)
        return true
    elseif head === :call && Base.moduleroot(m) === Main &&
           any(arg -> !(arg isa Module) && module_named(arg, m) === Main, args)
        return true
    end
    return any(inside, args)
end

"The same of a file that the code includes, found as `include` does."
function file_names_figures(@nospecialize(path), m::Module, search, calls)
    path isa AbstractString || return true
    from = Base.source_path(nothing)
    path = abspath(from === nothing ? path : joinpath(dirname(from), path))
    isfile(path) || return true
    code = Meta.parseall(read(path, String))
    return task_local_storage(:SOURCE_PATH, path) do
        names_figures(code, m, search, calls, own_names(code))
    end
end

"The names of the variables, arguments and loop variables that code has."
function own_names(@nospecialize(ex), names = Set{Symbol}())
    ex isa Expr || return names
    if ex.head in (:(=), :function, :->)
        add_names!(names, ex.args[1])
    elseif ex.head === :local
        foreach(arg -> add_names!(names, arg), ex.args)
    end
    foreach(arg -> own_names(arg, names), ex.args)
    return names
end

function add_names!(names, @nospecialize(ex))
    if ex isa Symbol
        push!(names, ex)
    elseif ex isa Expr && ex.head in (:tuple, :parameters, :call, :block)
        foreach(arg -> add_names!(names, arg), ex.args)
    elseif ex isa Expr && ex.head in (:(::), :(=), :kw, :..., :where)
        add_names!(names, ex.args[1])
    end
    return
end

imported(ex) = ex isa Symbol ? (ex,) : ex isa Expr ? Iterators.flatten(map(imported, ex.args)) : ()

function module_named(@nospecialize(ex), m::Module)
    ex isa GlobalRef && return module_named(ex.name, ex.mod)
    if Meta.isexpr(ex, :., 2) && ex.args[2] isa QuoteNode
        m = module_named(ex.args[1], m)
        m === nothing && return nothing
        ex = ex.args[2].value
    end
    ex isa Symbol && isdefined(m, ex) || return nothing
    found = getglobal(m, ex)
    return found isa Module ? found : nothing
end

const TEXT_OR_NUMBER = Union{Number, AbstractString, AbstractChar, Symbol, Missing, Nothing}
const LIST = isdefined(Base, :Memory) ? Union{Array, Base.Memory} : Array

"Whether nothing but numbers and text can be in a value of the type."
is_plain(@nospecialize(type)) =
    type <: TEXT_OR_NUMBER || type isa DataType && type <: LIST && is_plain(eltype(type))

"""Whether a value is part of a figure, holds one a few levels down (a named tuple, a
dictionary, a viewer object), or runs code that uses figures when it is called."""
function leads_to_figures(@nospecialize(x), search, calls, levels = 3)
    x isa Module && return is_figures(x)
    type = x isa Type ? x : typeof(x)
    plain = Base.unwrap_unionall(type)
    # `Base.loaded_modules` holds every module, whatever it is asked for.
    plain isa DataType && !is_plain(typeof(x)) && x !== Base.loaded_modules || return false
    home = parentmodule(plain)
    is_figures(home) && return true
    levels > 0 && is_new!(search, x, calls, levels) || return false
    # Makie adds methods to functions such as `normalize` too, which are not its own.
    if follow(home, CALLS) >= 0
        callee = !(x isa Type) ? type : isabstracttype(plain) ? Type{x} : Type{<:x}
        draws_when_called(Tuple{callee, Vararg{Any}}, search, calls) && return true
        # A function made inside another, as by `do`, is there as its type only.
        x isa Type && plain <: Function && !isabstracttype(plain) &&
            draws_when_called(Tuple{x, Vararg{Any}}, search, calls) && return true
    end
    x isa Type && return false
    # What a dictionary or a set is made of is no level of its own.
    below = levels - !(x isa Union{AbstractDict, AbstractSet})
    held(@nospecialize(y)) = leads_to_figures(y, search, calls, below)
    x isa LIST || return any(i -> isdefined(x, i) && held(getfield(x, i)), 1:nfields(x))
    # Where only the type matters, one is as good as all.
    some = isbitstype(eltype(x)) ? (1:min(1, length(x))) : eachindex(x)
    return any(some) do i
        isassigned(x, i) && ((search.left -= 1) < 0 || held(x[i]))
    end
end

function draws_when_called(@nospecialize(signature), search, calls)
    is_new!(search, signature, calls) || return false
    for match in Base._methods_by_ftype(signature, -1, Base.get_world_counter())
        method = match.method
        is_figures(method.module) && return true
        left = follow(method.module, calls)
        left >= 0 && isdefined(method, :source) || continue
        code = Base.uncompressed_ast(method).code
        any(code) do line
            names_figures(as_written(line, code), method.module, search, left)
        end && return true
    end
    return false
end

"""A line of lowered code with its names as they were written: there, `Package.plot(x)`
is three lines, each of which refers to the one before."""
function as_written(@nospecialize(line), code)
    Meta.isexpr(line, :(=)) && return as_written(line.args[2], code)
    Meta.isexpr(line, :call) || return line
    args = map(line.args) do arg
        named = arg isa Core.SSAValue ? code[arg.id] : nothing
        return named isa GlobalRef ? named : is_property(named) ? as_written(named, code) : arg
    end
    return is_property(line) ? Expr(:., args[2], args[3]) : Expr(:call, args...)
end

is_property(@nospecialize(ex)) = Meta.isexpr(ex, :call, 3) && ex.args[3] isa QuoteNode &&
    ex.args[1] isa GlobalRef && ex.args[1].name === :getproperty

"Whether `x` has not been looked into with as many calls and levels left. It has now."
function is_new!(search, @nospecialize(x), calls, levels = 3)
    done = get!(() -> fill(-1, 3), search.seen, x)
    any(>=(calls), done[levels:3]) && return false
    done[levels] = calls
    return true
end

# ---- libraries with threads of their own -----------------------------------

const HYPRE = Base.PkgId(Base.UUID("b5ffcf37-a2bd-41ab-a3da-4bd9bc8ad771"), "HYPRE")
const POLYESTER = Base.PkgId(Base.UUID("1d0040c9-8b98-4ee7-8388-3f51789ca0ad"), "PolyesterWeave")

"""Set a library that has just been loaded to leave the figures' thread to them.

HYPRE, JutulDarcy's linear solver, is to compute on one core for a simulation that a
figure's callback runs, as HYPRE.jl does unless told otherwise. That holds only for the
thread that says so, and on any other HYPRE takes every core there is.

Polyester threads the loops of BattMo and many other packages with a worker on every thread
from the second on. The one on the figures' thread waits for the next loop without letting
the figures go on. Taken here and never given back, no loop uses it."""
function limit(id)
    library = get(Base.loaded_modules, id, nothing)
    library === nothing && return
    if id == HYPRE
        on_figures_thread(() -> Base.invokelatest(() -> library.SetNumThreads(1)))
    elseif id == POLYESTER
        Base.invokelatest(() -> library.request_threads(1, UInt(1) << (THREAD[] - 2)))
    end
    return
end

# ---- switching it on -------------------------------------------------------

"""Give live figures a thread of their own from here on, when this Julia can; whether
they have one. The session's code then goes through `run`."""
function start!()
    THREAD[] == 0 || return true
    isdefined(Base.Experimental, :make_io_thread) && isdefined(Main, :KernelThreads) || return false
    others = Main.KernelThreads.others()
    isempty(others) && return false
    # The event loop is this thread's otherwise: no timer would end while it computes,
    # and Makie's redraws wait for one.
    Base.Experimental.make_io_thread()
    THREAD[], CODE[], LOADED[] = first(others), current_task(), 0
    Main.KernelThreads.serve(THREAD[])
    schedule(Task(share))
    Threads.@spawn :default watch()
    Main.RUN_CODE[], Main.RUN_HOOK[] = run_call, run_hook
    foreach(limit, (HYPRE, POLYESTER))
    push!(Base.package_callbacks, limit)  # when they are loaded later
    return true
end

run_call(code) = (TOOK_TURNS[] = false; PATIENCE[] = EVER; run(code))

"""Run what is to run after an eval, such as saving a figure it ended with: in turns with
the figures when the eval has taken turns, its value leads to one, or the function does."""
function run_hook(hook, @nospecialize(value))
    uses(@nospecialize(x)) = Base.invokelatest(uses_figures, x)
    try
        take_turns(TOOK_TURNS[] || uses(value) || uses(hook))
        return Base.invokelatest(hook, value)
    finally
        take_turns(false)
    end
end

end # module
