// First in a page of the user's own, before anything of the page runs. The page is
// closed off (`PagePanel`): the window around it can only send it messages, so this
// carries out what they say, and keeps what the page complains of.
(() => {
  let reported = [];
  const report = (text) => reported.length < 20 && reported.push(String(text).slice(0, 500));
  addEventListener(
    "error",
    ({ message, target }) => report(message ?? `${target.src || target.href} could not be loaded`),
    true, // what does not load tells only itself
  );
  addEventListener("unhandledrejection", ({ reason }) => report(reason?.message ?? reason));
  const consoleError = console.error;
  console.error = (...said) => {
    report(said.map((part) => part?.message ?? part).join(" "));
    consoleError.apply(console, said);
  };

  // A 3D view's picture is gone once it is on the screen, unless it is asked to stay.
  const getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, options) {
    const keeps = /^webgl/.test(kind) ? { ...options, preserveDrawingBuffer: true } : options;
    return getContext.call(this, kind, keeps);
  };

  addEventListener("message", async ({ source, data }) => {
    if (source !== parent || typeof data?.makker !== "number") return;
    let said;
    try {
      said = { value: await (0, eval)(data.code) };
    } catch (error) {
      said = { error: String(error?.message ?? error) };
    }
    parent.postMessage({ makker: data.makker, ...said, reported }, "*");
    reported = [];
  });
})();
