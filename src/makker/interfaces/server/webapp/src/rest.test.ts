// A hidden figure lets go of its canvas (`rest.js` of the Julia runtime package), on a
// stand-in for WGLMakie's screen.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, expect, it, type Mock, vi } from "vitest";

const script = readFileSync(
  resolve(__dirname, "../../../../julia_runtime/Makker/src/rest.js"),
  "utf-8",
);
let shown: boolean;
let canvas: HTMLCanvasElement;
let draw: Mock<() => void>;
let screen: { canvas: HTMLCanvasElement; renderer?: { render: () => void }; picking_target: { dispose: () => void } };
const size = () => [canvas.width, canvas.height];
const second = () => vi.advanceTimersByTime(1000);

beforeEach(() => {
  vi.useFakeTimers();
  shown = true;
  draw = vi.fn<() => void>();
  canvas = document.createElement("canvas");
  [canvas.width, canvas.height] = [3200, 2000];
  canvas.getClientRects = () => (shown ? [{}] : []) as unknown as DOMRectList;
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockImplementation(() => size().join("x"));
  screen = { canvas, renderer: { render: draw }, picking_target: { dispose: vi.fn() } };
  vi.stubGlobal("WGL", { render_scene: () => screen.renderer!.render() });
  (0, eval)(`(${script}\n)`)({ screen });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("lets go of a hidden figure's canvas and has it back in the first frame it is shown", () => {
  second();
  expect(size()).toEqual([3200, 2000]);
  shown = false;
  second();
  expect(size()).toEqual([1, 1]);
  expect(screen.picking_target.dispose).toHaveBeenCalledOnce();
  screen.renderer!.render(); // WGLMakie's own loop
  expect(draw).not.toHaveBeenCalled();

  shown = true;
  vi.advanceTimersToNextFrame();
  expect(size()).toEqual([3200, 2000]);
  expect(draw).toHaveBeenCalledOnce();
});

it("draws a hidden figure when its picture is asked for, and then rests again", () => {
  shown = false;
  second();
  expect(canvas.toDataURL()).toBe("3200x2000");
  expect(draw).toHaveBeenCalledOnce();
  second();
  expect(size()).toEqual([1, 1]);
});

it("keeps the size Julia gave the figure while it was hidden", () => {
  shown = false;
  second();
  [canvas.width, canvas.height] = [1200, 900];
  second();
  expect(size()).toEqual([1, 1]);
  shown = true;
  vi.advanceTimersToNextFrame();
  expect(size()).toEqual([1200, 900]);
});

it("ends with the figure", () => {
  delete screen.renderer; // as WGLMakie disposes of a screen
  shown = false;
  second();
  expect(size()).toEqual([3200, 2000]);
  expect(vi.getTimerCount()).toBe(0);
});
