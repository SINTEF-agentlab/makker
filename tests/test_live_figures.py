"""Live figures answer while Julia computes (``julia_runtime/Makker/src/live.jl``).

These need only ``julia`` on PATH: the module uses no package, and a small one named
Makie stands in for the real one. A loop on the figures' thread stands in for a figure
that redraws itself, and notices when the session's code touches a figure meanwhile.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from makker.kernel import JuliaKernel, KernelConfig
from makker.paths import PACKAGE_ROOT

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("julia") is None, reason="requires `julia` on PATH"),
]

LIVE_JL = PACKAGE_ROOT / "julia_runtime" / "Makker" / "src" / "live.jl"

MAKIE = """
module Makie
__precompile__(false)
export Figure, draw!, density, volume
density(x) = Figure(x)
volume(x) = Figure(x)
mutable struct Figure; x::Int; end
const REDRAWS = Ref(0)
const DRAWING = Ref(false)
draw!(f) = (DRAWING[] && error("both at once"); f.x += 1; Threads.threadid())
end
"""

# Has no Makie, like a simulator, and like a user's package plots with one that has.
SIMULATOR = """
module Simulator
__precompile__(false)
import Plotter
simulate(n) = step(n)
step(n) = sum(sin, 1:n)
show_case(f) = Plotter.plot_case(f)
end
"""

PLOTTER = """
module Plotter
__precompile__(false)
import Makie
plot_case(f) = Makie.draw!(f)
end
"""

SETUP = """
include({live})
push!(LOAD_PATH, {packages})
import Simulator
using Makie
fig = Figure(0)
redraws() = Makie.REDRAWS[]
function compute(seconds)
    x, start = 0.0, time_ns()
    while time_ns() - start < seconds * 1e9
        x += sum(sin, 1:10^4)
    end
    return x
end
animated = Ref(true)
redraw() = while animated[]
    Makie.DRAWING[] = true
    compute(0.001)
    Makie.DRAWING[] = false
    Makie.REDRAWS[] += 1
    sleep(0.002)
end
# Like Makker's own, uses no figure but the one it is given.
let id = Base.PkgId(Makie)
    push!(AFTER_EVAL, function (value)
        makie = Base.loaded_modules[id]
        value isa makie.Figure || return
        before = makie.REDRAWS[]; makie.draw!(value); compute(0.2)
        global during = makie.REDRAWS[] - before
    end)
end
MakkerLive.start!() && (MakkerLive.on_figures_thread(redraw); true)
"""


async def _value(kernel: JuliaKernel, code: str) -> str:
    result = await asyncio.wait_for(kernel.eval(code), timeout=60)
    assert result.error is None, result.error
    return result.output


@pytest_asyncio.fixture
async def julia(tmp_path: Path) -> AsyncIterator[JuliaKernel]:
    """A session with a live figure that redraws itself all the time."""
    (tmp_path / "Makie.jl").write_text(MAKIE)
    (tmp_path / "Simulator.jl").write_text(SIMULATOR)
    (tmp_path / "Plotter.jl").write_text(PLOTTER)
    setup = SETUP.format(
        live=json.dumps(LIVE_JL.as_posix()), packages=json.dumps(tmp_path.as_posix())
    )
    async with JuliaKernel(KernelConfig(threads="2", cwd=tmp_path)) as kernel:
        if await _value(kernel, setup) != "true":
            pytest.skip("this Julia cannot give live figures a thread of their own")
        yield kernel


async def test_figures_go_on_while_other_code_computes(julia: JuliaKernel) -> None:
    code = "before = redraws(); compute(1); redraws() - before"
    assert int(await _value(julia, code)) > 20
    # Also once the session's code has drawn something.
    assert int(await _value(julia, f"draw!(fig); {code}")) > 20


# As a server's requests are: handed over by a thread that is neither the session's nor
# the figures'. Each is a chance for Julia to wake the one that does not run it.
REQUESTS = """
answered = Ref(0)
Threads.@spawn :default for i in 1:20
    sleep(0.01)
    wait(Threads.@spawn :interactive (answered[] += 1))
end;
"""


async def test_requests_are_answered_while_nothing_runs(julia: JuliaKernel) -> None:
    await _value(julia, f"animated[] = false; sleep(0.1); {REQUESTS}")
    await asyncio.sleep(1)
    assert await _value(julia, "answered[]") == "20"


async def test_code_that_uses_figures_takes_turns_with_them(julia: JuliaKernel) -> None:
    """They stand still while it computes and go on while it waits."""
    alone = "let before = redraws(); draw!(fig); compute(0.5); redraws() - before; end"
    assert await _value(julia, alone) == "0"
    shared = """
    let before = redraws()
        for i in 1:200
            draw!(fig); compute(0.0005); draw!(fig)
            sleep(0.003)
        end
        redraws() - before
    end
    """
    assert int(await _value(julia, shared)) > 20
    # A printed line is a wait too, and too short a one to hand them the turn.
    printed = "@elapsed(for i in 1:2000; draw!(fig); println(i); draw!(fig); end) < 5"
    assert (await _value(julia, printed)).endswith("true")


async def test_a_yield_hands_over_the_turn(julia: JuliaKernel) -> None:
    """As in a loop that waits for a click, which is handled on the figures' thread."""
    code = """
    let before = redraws(), start = time()
        while redraws() - before < 20 && time() - start < 10; draw!(fig); yield(); end
        redraws() - before
    end
    """
    assert await _value(julia, code) == "20"


async def test_a_wait_that_fails_keeps_the_turn(julia: JuliaKernel) -> None:
    """A channel that a solver closes ends the loop that plots what comes from it."""
    code = """
    let results = Channel{Int}(1)
        Threads.@spawn (sleep(0.05); put!(results, 1); sleep(0.05); close(results))
        for _ in results; draw!(fig); end
        before = redraws(); draw!(fig); compute(0.3); redraws() - before
    end
    """
    assert await _value(julia, code) == "0"


async def test_a_long_callback_holds_up_only_code_that_uses_figures(julia: JuliaKernel) -> None:
    """Also when a timer is due on the session's thread, which waits for its turn."""
    await _value(julia, "ticks = Ref(0); timer = Timer(t -> (ticks[] += 1), 0; interval = 0.02);")
    callback = "MakkerLive.on_figures_thread(() -> compute(2));"
    code = f"{callback} @elapsed(for i in 1:5; sleep(0.03); end) < 1"
    assert await _value(julia, code) == "true"
    # The timer has its turn again after that, also when the code never quite waits.
    waiting = """
    let before = ticks[], start = time()
        while ticks[] < before + 5 && time() - start < 10; yield(); end
        time() - start < 5
    end
    """
    assert await _value(julia, waiting) == "true"


async def test_a_failure_ends_the_turn(julia: JuliaKernel) -> None:
    failed = await julia.eval('let; draw!(fig); error("no such cell"); end')
    assert failed.error is not None and "no such cell" in failed.error
    assert "MakkerLive" not in failed.error  # the trace is of the session's code
    # Its lines are the call's, also where one holds several statements.
    failed = await julia.eval('x = 1\ny = 2\nz = 3; error("no such cell")')
    assert failed.error is not None and "none:3" in failed.error
    assert int(await _value(julia, "n = redraws(); compute(0.5); redraws() - n")) > 10


@pytest.mark.parametrize(
    "code",
    [
        "compute(60)",
        "sleep(60)",
        "let; draw!(fig); compute(60); end",
        "let; draw!(fig); sleep(60); end",
        "while true; draw!(fig); yield(); end",
        "push!(AFTER_EVAL, value -> draw!(fig)); sleep(60)",
    ],
)
@pytest.mark.parametrize("busy", [False, True], ids=["", "busy"])
async def test_an_interrupt_reaches_code_beside_a_live_figure(
    julia: JuliaKernel, code: str, busy: bool
) -> None:
    """Also while a callback computes on the figures' thread, so the code cannot have
    the turn it waits for."""
    await _value(julia, "kept = 7; busy = Ref(false)")
    if busy:
        await _value(julia, "busy[] = true")
        callback = "MakkerLive.on_figures_thread(() -> while busy[]; compute(0.01); end);"
        await _value(julia, callback)
    task = asyncio.create_task(julia.eval(code))
    await asyncio.sleep(0.5)
    task.cancel()
    async with asyncio.timeout(3):
        with pytest.raises(asyncio.CancelledError):
            await task
    assert julia.cancel_preserved_state
    assert await _value(julia, "busy[] = false; kept") == "7"
    assert int(await _value(julia, "n = redraws(); compute(0.5); redraws() - n")) > 10


async def _stop(kernel: JuliaKernel, code: str, after: float = 0.5) -> str:
    """Cancel code that runs, and what it printed."""
    printed: list[str] = []
    task = asyncio.create_task(kernel.eval(code, on_chunk=lambda chunk: printed.append(chunk.text)))
    await asyncio.sleep(after)
    task.cancel()
    async with asyncio.timeout(3):
        with pytest.raises(asyncio.CancelledError):
            await task
    assert kernel.cancel_preserved_state
    return "".join(printed)


async def test_what_runs_after_an_interrupt_takes_turns(julia: JuliaKernel) -> None:
    """Clean-up code and hooks, which a redraw would otherwise run into."""
    code = """
    clashes, drawn = Ref(0), Ref(0)
    tidy() = for i in 1:20
        try; draw!(fig); compute(0.002); draw!(fig); drawn[] += 1; catch; clashes[] += 1; end
    end;
    """
    await _value(julia, code)
    for rest in ("sleep(60)", "compute(60)") * 3:
        await _stop(julia, f"try; draw!(fig); {rest}; finally; tidy(); end", 0.3)
    assert await _value(julia, "(clashes[], drawn[])") == "(0, 120)"
    await _value(julia, "push!(AFTER_EVAL, value -> tidy()); drawn[] = 0;")
    for rest in ("sleep(60)", "compute(60)"):
        await _stop(julia, f"draw!(fig); {rest}", 0.3)
    assert await _value(julia, "pop!(AFTER_EVAL); (clashes[], drawn[])") == "(0, 60)"


async def test_a_callback_that_never_ends_can_be_told(julia: JuliaKernel) -> None:
    """An interrupt does not reach it, but ends each call that waits for it, whose
    clean-up code then waits no longer than a moment."""
    callback = "MakkerLive.on_figures_thread(() -> while busy[]; compute(0.01); end)"
    cleans_up = f"""
    try; draw!(fig); {callback}; sleep(60)
    finally; for i in 1:30; draw!(fig); sleep(0.001); end; end
    """
    await _value(julia, "busy = Ref(true);")
    await _stop(julia, cleans_up)
    assert "reset_julia" in await _stop(julia, "draw!(fig)", 7.5)
    assert await _stop(julia, "draw!(fig)") == ""
    assert await _value(julia, "compute(0.1); busy[] = false") == "false"
    assert int(await _value(julia, "draw!(fig); n = redraws(); compute(0.5); redraws() - n")) > 10


async def test_a_solver_started_by_a_callback_takes_one_core(julia: JuliaKernel) -> None:
    """HYPRE's number of threads holds for the thread that sets it."""
    code = """
    module Solver; const SET = Ref((0, 0)); SetNumThreads(n) = SET[] = (n, Threads.threadid()); end
    Base.loaded_modules[MakkerLive.HYPRE] = Solver
    foreach(hear -> hear(MakkerLive.HYPRE), Base.package_callbacks)
    sleep(0.2); delete!(Base.loaded_modules, MakkerLive.HYPRE)
    Solver.SET[] == (1, MakkerLive.THREAD[])
    """
    assert await _value(julia, code) == "true"


async def test_threaded_loops_use_other_threads(julia: JuliaKernel) -> None:
    """Polyester's first worker is on the figures' thread, and no loop uses one that is taken."""
    code = """
    module Weave; const TAKEN = []; request_threads(n, workers) = push!(TAKEN, (n, workers)); end
    Base.loaded_modules[MakkerLive.POLYESTER] = Weave
    foreach(hear -> hear(MakkerLive.POLYESTER), Base.package_callbacks)
    delete!(Base.loaded_modules, MakkerLive.POLYESTER)
    Weave.TAKEN == [(1, 0b1)]
    """
    assert await _value(julia, code) == "true"


async def test_a_long_list_is_looked_at_quickly(julia: JuliaKernel) -> None:
    code = """
    words = [string(i) for i in 1:10^6]; mixed = Vector{Any}(1:10^6)
    table = (a = words, b = Vector{Union{Missing, Float64}}(rand(10^6)))
    judge(code) = MakkerLive.uses_figures(Meta.parse(code))
    """
    await _value(julia, f'{code}; judge("table"); judge("mixed");')
    assert await _value(julia, 'judge("length(table.a)")') == "false"
    assert await _value(julia, '@elapsed(judge("(table, words)")) < 0.05') == "true"
    # Too long to go through: it might.
    assert await _value(julia, 'judge("mixed")') == "true"
    assert await _value(julia, '@elapsed(judge("mixed")) < 0.5') == "true"


async def test_a_script_is_judged_by_the_statement(julia: JuliaKernel, tmp_path: Path) -> None:
    """The simulation in a script that also plots runs beside the figures."""
    (tmp_path / "study.jl").write_text(
        "draw!(fig)\nbefore = redraws()\ncompute(0.5)\nafter = redraws()\ndraw!(fig)\n"
    )
    assert int(await _value(julia, 'include("study.jl"); after - before')) > 10


async def test_what_the_code_leaves_running_takes_turns(julia: JuliaKernel) -> None:
    """A timer or a task that code started draws on the session's thread later on: with
    nothing else to do there, and while other code waits."""
    code = """
    drawn = Ref(0); failed = Ref{Any}(nothing)
    step() = try; draw!(fig); compute(0.002); draw!(fig); drawn[] += 1; catch e; failed[] = e; end
    timer = Timer(t -> step(), 0; interval = 0.01)
    @async while isopen(timer); step(); sleep(0.01); end;
    """
    await _value(julia, code)
    await asyncio.sleep(0.5)
    assert int(await _value(julia, "before = drawn[]")) > 10
    await _value(julia, "for i in 1:100; compute(0.001); sleep(0.003); end")
    assert await _value(julia, "(drawn[] > before + 10, failed[])") == "(true, nothing)"
    # They hold up neither the figures nor the code that computes.
    assert int(await _value(julia, "n = redraws(); compute(0.5); redraws() - n")) > 10
    assert await _value(julia, "close(timer); sleep(0.05); failed[] === nothing") == "true"


async def test_what_runs_after_an_eval_takes_turns_too(julia: JuliaKernel) -> None:
    """As saving a picture of the figure an eval ended with does."""
    await _value(julia, "fig")
    assert await _value(julia, "during") == "0"


async def test_every_hook_takes_turns(julia: JuliaKernel) -> None:
    """One added once figures are live, and one that runs after another."""
    hook = """
    push!(AFTER_EVAL, function (value)
        before = redraws(); draw!(fig); compute(0.2); global later = redraws() - before
    end);
    """
    await _value(julia, hook)
    for code in ("fig", "draw!(fig); nothing"):
        await _value(julia, code)
        assert await _value(julia, "seen = later") == "0", code


async def test_which_code_uses_figures(julia: JuliaKernel, tmp_path: Path) -> None:
    await _value(
        julia,
        """
        begin
            struct Viewer; figure; end
            struct Dash; n; Dash(n) = (draw!(fig); new(n)); end
            struct Painter; n; end; (p::Painter)(f) = draw!(f); painter = Painter(1)
            struct Rock; n; end; rock = Rock(1)
            panel(f) = (f.x += 1); overview() = panel(Figure(1)); study(n) = compute(n) + n
            viewer = Viewer(fig); named = (figure = fig, n = 1); listed = [1, fig]
            figures = Dict("a" => fig); show_it = let f = fig; () -> f; end; numbers = [1.0]
            deep = Viewer(Viewer(fig)); outer = Viewer(deep); ex = :(draw!(fig))
            many = Any[1:60; fig]; plain = Any[1:60; "a"]
            show_case(f) = Simulator.show_case(f); from_main() = Main.fig
            show_named(f) = (show = Simulator.show_case; show(f))
            each(fs) = foreach(fs) do f; draw!(f); end
            inner(f) = (paint(g) = draw!(g); paint(f)); drawn(fs) = [draw!(f) for f in fs]
            sums(ns) = (add(n) = n + 1; map(n -> add(n), ns))
            by_id = IdDict("a" => fig); set = Set([fig]); keyed = Dict(fig => 1)
            weak = WeakKeyDict(fig => 1); back = (plots = Makie,)
            later = push!(Any[Ref{Any}(i) for i in 1:60], Ref{Any}(fig))
            tables = (Set([1]), IdDict(1 => "a"), Dict(:a => Dict(:b => [1.0])), [Rock(1)])
        end;
        """,
    )
    (tmp_path / "plots.jl").write_text("overview()")
    (tmp_path / "sums.jl").write_text("compute(1)")
    # Read next to the file that includes it, not in the working folder.
    (tmp_path / "sub").mkdir()
    (tmp_path / "setup.jl").write_text("compute(1)")
    (tmp_path / "sub" / "setup.jl").write_text("overview()")
    (tmp_path / "sub" / "run.jl").write_text('x = include("setup.jl")')
    uses = [
        "fig",
        "fig.x = 1",
        "Figure(1)",
        "Makie.Figure(1)",
        "using WGLMakie",
        "import Makie: Figure",
        "overview()",
        "map(i -> overview(), 1:3)",
        "f(x) = draw!(x)",
        "@time overview()",
        "viewer",
        "named.figure",
        "listed[2]",
        'figures["a"]',
        "show_it()",
        'include("plots.jl")',
        'include("missing.jl")',
        'x = include("sub/run.jl")',
        # Functions made inside others.
        "each([fig2])",
        "inner(1)",
        "drawn(1:3)",
        # In any dictionary or set, and anywhere in a list.
        "by_id",
        "set",
        "first(keys(keyed))",
        "weak",
        "later[61]",
        "back.plots.draw!(1)",
        # Constructors and objects that are called.
        "Dash(1)",
        "map(Dash, 1:3)",
        "painter(3)",
        # By way of a package that plots with another, also from a function.
        "Simulator.show_case(1)",
        "show_case(1)",
        "show_named(1)",
        "from_main()",
        # What only shows when it runs.
        "eval(ex)",
        "@eval $ex",
        'include_string(Main, "draw!(fig)")',
        "foreach(include, files)",
        "getglobal(Main, :fig)",
        "(outer, deep)",
        "many[61]",
        # A name of Makie's, called.
        "volume(1)",
        "for volume in 1:3; density(volume); end",
    ]
    no_use = [
        "study(1)",
        "Simulator.simulate(3)",
        "result = map(study, 1:3)",
        "numbers",
        "not_defined_yet(1)",
        "using LinearAlgebra",
        "f(x) = study(x)",
        "for i in 1:3; println(study(i)); end",
        "Threads.@threads for i in 1:3; study(i); end",
        'include("sums.jl")',
        "Rock(1)",
        "rock",
        "plain[61]",
        "sums(1:3)",
        "tables",
        "Base.loaded_modules",
        # Names that Makie has too, for something else.
        "study(1; density = 5)",
        "for volume in 1:3; study(volume); end",
        "[study(volume) for volume in 1:3]",
        "let density = 2; study(density); end",
        "map(1:3) do volume; study(volume); end",
        "volume, density = study(1), study(2)",
        "weigh(volume; density = 1) = density * volume",
    ]
    for want, codes in (("true", uses), ("false", no_use)):
        for code in codes:
            scan = f"MakkerLive.uses_figures(Meta.parse({json.dumps(code)}))"
            assert await _value(julia, scan) == want, code
