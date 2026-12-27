// Rest for a hidden figure. The web UI keeps the page of a figure whose tab is not shown,
// so that it comes back as it was, and WGLMakie goes on drawing it, 30 times a second, on
// a canvas that holds hundreds of MB of graphics memory on a sharp screen, whatever the
// figure shows. With several figures that adds up to more than a browser has. So a hidden
// one lets go of its canvas and draws nothing. Its data stays, and it has the canvas back
// before the first frame that shows it, or when its picture is asked for.
(scene) => {
    const screen = scene.screen;
    const { canvas, renderer } = screen;
    const draw = renderer.render;
    // Asked of the frame: in Safari what is inside a hidden one still has its place.
    const hidden = () => (window.frameElement ?? canvas).getClientRects().length === 0;
    let size = null; // the canvas's own, while the figure rests

    const wake = () => {
        if (!size || !screen.renderer) return;
        // Unless Julia gave the figure another size meanwhile.
        if (canvas.width === 1) [canvas.width, canvas.height] = size;
        size = null;
        renderer.render = draw;
        WGL.render_scene(scene);
    };
    const wakeOnceShown = () => {
        if (!size) return;
        if (hidden()) requestAnimationFrame(wakeOnceShown);
        else wake();
    };
    const rest = () => {
        const resting = size !== null;
        size = [canvas.width, canvas.height];
        canvas.width = canvas.height = 1;
        screen.picking_target.dispose(); // three.js makes it again when it is used
        renderer.render = () => {};
        if (!resting) requestAnimationFrame(wakeOnceShown);
    };
    // A timer, since a hidden page may get no animation frames.
    const look = () => {
        if (!screen.renderer) return; // the figure is closed
        if (hidden() && canvas.width > 1) rest();
        setTimeout(look, 1000);
    };
    look();

    canvas.toDataURL = (...args) => {
        wake();
        return HTMLCanvasElement.prototype.toDataURL.apply(canvas, args);
    };
}
