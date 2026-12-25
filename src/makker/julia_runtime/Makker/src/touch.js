// Touch for a live figure. Makie takes its input from a mouse, and a phone sends a
// page mouse events for a tap but none for a drag or a pinch. This turns fingers on
// the figure's canvas into the mouse input Makie's own controls answer to:
//
//   tap                   a click
//   one finger, dragged   turns a 3D view, moves a slider, pans a 2D axis,
//                         scrolls an open menu
//   hold, then drag       the left button, whatever is under it (a 2D axis: zoom
//                         to a rectangle)
//   two fingers           pinch to zoom, move to pan
//   double tap            puts an axis or a 3D view back
//
// `areas` (from web_views.jl) says what lies where, as [kind, left, top, right,
// bottom, button] in shares of the figure; `asked` has it read again.
(canvas, areas, asked) => {
    const SLOP = 8; // a finger that moved less than this has not dragged
    const REACH = 20; // a control this near a finger is what it meant
    const HOLD_MS = 450;
    const DOUBLE_MS = 350;
    const ZOOM_STEP = 1.1; // one notch of the wheel, for Makie's cameras
    const SCROLL_STEP = 15; // one notch for its menus, in pixels of the figure
    const LEFT = 1, RIGHT = 2;

    // The page may show the frame scaled down, and a finger stays its own size.
    const shown = () => {
        try {
            const frame = window.frameElement;
            return frame ? frame.getBoundingClientRect().width / frame.clientWidth || 1 : 1;
        } catch {
            return 1;
        }
    };

    // --- what is sent, in order ---
    // WGLMakie passes the pointer's place on at most every 40 ms, a later one after
    // the click that followed it. So places go out no faster than that, and a click
    // waits for the place it happens at.
    const GAP_MS = 45;
    const queue = [];
    let timer = 0, moved = 0, ran = 0;
    const run = () => {
        timer = 0;
        while (queue.length) {
            const { move, after = 0, go } = queue[0];
            const wait = Math.max(move ? moved + GAP_MS : 0, ran + after) - Date.now();
            if (wait > 0) {
                timer = setTimeout(run, wait);
                return;
            }
            queue.shift();
            go();
            ran = Date.now();
            if (move) moved = ran;
        }
    };
    const send = (job) => {
        // Only the newest of several places in a row matters.
        if (job.move && queue.at(-1)?.move) queue.pop();
        queue.push(job);
        if (!timer) run();
    };
    const mouse = (type, p, buttons) =>
        canvas.dispatchEvent(new MouseEvent(type, { clientX: p.x, clientY: p.y, buttons, cancelable: true }));
    let held = 0;
    const moveTo = (p) => {
        const buttons = held;
        send({ move: true, go: () => mouse("mousemove", p, buttons) });
    };
    const press = (p, button) => {
        moveTo(p);
        held = button;
        send({
            go: () => {
                canvas.focus({ preventScroll: true }); // as a mouse does, for a real keyboard
                mouse("mousedown", p, button);
            },
        });
    };
    const release = (p, after) => {
        if (!held) return;
        held = 0;
        send({ after, go: () => mouse("mouseup", p, 0) });
    };
    const notch = (up) => send({
        go: () => canvas.dispatchEvent(new WheelEvent("wheel", { deltaY: up ? -1 : 1, cancelable: true })),
    });
    const control = (type) => send({
        go: () => canvas.dispatchEvent(new KeyboardEvent(type, { code: "ControlLeft", key: "Control" })),
    });
    const click = (p) => {
        press(p, LEFT);
        release(p, 60); // as long as a finger on a mouse button takes
    };

    // --- what a finger is on ---
    const place = (touch) => ({ x: touch.clientX, y: touch.clientY });
    const apart = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    // Never 0, which no number of steps leads to or from.
    const span = (a, b) => Math.max(apart(a, b), SLOP);
    const between = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
    /** What a finger is on, and the place in it. A control is met a little beside it,
     *  less so over an axis, which is itself something to drag. */
    const aim = (p) => {
        const box = canvas.getBoundingClientRect();
        const reach = REACH / shown();
        let axis = null, control = null, nearest = reach;
        for (const [kind, left, top, right, bottom, button] of areas.value) {
            const at = {
                x: Math.min(Math.max(p.x, box.left + left * box.width + 1), box.left + right * box.width - 1),
                y: Math.min(Math.max(p.y, box.top + top * box.height + 1), box.top + bottom * box.height - 1),
            };
            const away = apart(p, at);
            if (kind === "control") {
                if (away <= nearest) {
                    control = { kind, button, at };
                    nearest = away;
                }
            } else if (away === 0) {
                if (kind === "menu") return { kind, button, at }; // open, it lies over the rest
                axis = { kind, button, at };
            }
        }
        if (control && (!axis || nearest <= reach / 2)) return control;
        return axis ?? { kind: "other", button: LEFT, at: p };
    };

    // --- gestures ---
    // `now` is what the fingers are doing: null, a finger not yet moved ("wait"),
    // "drag", "scroll" (an open menu), "two", or "over" (some fingers lifted).
    let now = null;
    const NOT_TAPPED = { at: 0, x: 0, y: 0 };
    let tapped = NOT_TAPPED; // the last tap on an axis

    const endHold = () => clearTimeout(now?.hold);
    const startDrag = (button) => {
        endHold();
        now.what = "drag";
        press(now.at, button);
    };
    const startTwo = (touches) => {
        endHold();
        if (now) release(now.last);
        const [a, b] = [place(touches[0]), place(touches[1])];
        const middle = between(a, b);
        now = { what: "two", last: middle, span: span(a, b) };
        press(middle, RIGHT);
    };

    const onStart = (e) => {
        e.preventDefault(); // no page scroll or zoom, and no mouse events of the browser's own
        if (e.touches.length === 2) return startTwo(e.touches);
        if (e.touches.length !== 1) return;
        asked.notify(Date.now()); // code may have changed the layout since
        const p = place(e.touches[0]);
        const { at } = aim(p);
        now = { what: "wait", at, from: p, last: at };
        now.hold = setTimeout(() => {
            if (now?.what === "wait" && aim(p).kind !== "menu") startDrag(LEFT);
        }, HOLD_MS);
    };

    const onMove = (e) => {
        e.preventDefault();
        if (!now) return;
        if (now.what === "two") {
            if (e.touches.length < 2) return;
            const [a, b] = [place(e.touches[0]), place(e.touches[1])];
            now.last = between(a, b);
            moveTo(now.last);
            const wide = span(a, b);
            for (; wide > now.span * ZOOM_STEP; now.span *= ZOOM_STEP) notch(true);
            for (; wide < now.span / ZOOM_STEP; now.span /= ZOOM_STEP) notch(false);
            return;
        }
        const p = place(e.touches[0]);
        if (now.what === "wait") {
            if (apart(p, now.from) < SLOP / shown()) return;
            const { kind, button, at } = aim(now.from);
            now.at = at;
            if (kind === "menu") {
                endHold();
                now.what = "scroll";
                now.y = now.from.y;
                moveTo(at);
            } else startDrag(button);
        }
        if (now.what === "drag") {
            // From where the control was met, not from where the finger came down.
            now.last = { x: now.at.x + p.x - now.from.x, y: now.at.y + p.y - now.from.y };
            moveTo(now.last);
        } else if (now.what === "scroll") {
            for (; p.y < now.y - SCROLL_STEP; now.y -= SCROLL_STEP) notch(false);
            for (; p.y > now.y + SCROLL_STEP; now.y += SCROLL_STEP) notch(true);
        }
    };

    const onEnd = (e) => {
        e.preventDefault();
        if (!now) return;
        endHold();
        if (now.what === "wait" && e.type === "touchend") {
            const { kind, at } = aim(now.from);
            const again = Date.now() - tapped.at < DOUBLE_MS && apart(at, tapped) < REACH / shown();
            if (again && kind === "axis") {
                control("keydown");
                click(at);
                control("keyup");
                tapped = NOT_TAPPED;
            } else {
                click(at);
                tapped = kind === "axis" ? { at: Date.now(), ...at } : NOT_TAPPED;
            }
        } else release(now.last);
        now = e.touches.length ? { what: "over", last: now.last } : null;
    };

    canvas.style.touchAction = "none";
    canvas.addEventListener("touchstart", onStart, { passive: false });
    canvas.addEventListener("touchmove", onMove, { passive: false });
    canvas.addEventListener("touchend", onEnd, { passive: false });
    canvas.addEventListener("touchcancel", onEnd, { passive: false });
}
