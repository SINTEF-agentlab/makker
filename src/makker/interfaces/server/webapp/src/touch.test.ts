// Fingers on a live figure (julia_runtime/Makker/src/touch.js, which runs in the
// figure's own page): what mouse input each gesture becomes.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { afterEach, beforeEach, expect, it, vi } from "vitest";

const script = readFileSync(
  resolve(__dirname, "../../../../julia_runtime/Makker/src/touch.js"),
  "utf8",
);
type Area = [kind: string, left: number, top: number, right: number, bottom: number, button: number];
const work = (0, eval)(script.slice(script.indexOf("(canvas"))) as (
  canvas: HTMLCanvasElement,
  areas: { value: Area[] },
  asked: { notify: (at: number) => void },
) => void;

const LEFT = 1;
const RIGHT = 2;
let canvas: HTMLCanvasElement;
let areas: { value: Area[] };
let sent: string[];

beforeEach(() => {
  vi.useFakeTimers();
  canvas = document.createElement("canvas");
  canvas.getBoundingClientRect = () => new DOMRect(0, 0, 400, 400);
  sent = [];
  for (const type of ["mousedown", "mouseup"])
    canvas.addEventListener(type, (e) => {
      const { clientX, clientY, buttons } = e as MouseEvent;
      sent.push(`${type} ${clientX},${clientY} ${buttons}`);
    });
  canvas.addEventListener("wheel", (e) => sent.push(e.deltaY < 0 ? "wheel up" : "wheel down"));
  canvas.addEventListener("keydown", (e) => sent.push(`key ${e.key}`));
  areas = { value: [["axis", 0, 0, 1, 0.8, RIGHT]] };
  work(canvas, areas, { notify: () => {} });
});
afterEach(() => vi.useRealTimers());

type Point = [x: number, y: number];
function touch(type: string, ...points: Point[]) {
  const e = new Event(type, { cancelable: true });
  Object.assign(e, { touches: points.map(([clientX, clientY]) => ({ clientX, clientY })) });
  canvas.dispatchEvent(e);
  vi.advanceTimersByTime(50);
}
function tap(...at: Point) {
  touch("touchstart", at);
  touch("touchend");
  vi.advanceTimersByTime(100);
}

it("one finger drags with the button the axis moves by", () => {
  touch("touchstart", [100, 100]);
  touch("touchmove", [150, 100]);
  touch("touchend");
  expect(sent).toEqual(["mousedown 100,100 2", "mouseup 150,100 0"]);
});

it("held first, it drags with the left button", () => {
  touch("touchstart", [100, 100]);
  vi.advanceTimersByTime(500);
  touch("touchmove", [150, 100]);
  touch("touchend");
  expect(sent[0]).toBe(`mousedown 100,100 ${LEFT}`);
});

it("a tap clicks, on a control also a little beside it", () => {
  // A checkbox that lies over the axis, as a viewer's controls do, and one below it.
  areas.value.push(["control", 0.5, 0.5, 0.525, 0.525, LEFT], ["control", 0.5, 0.95, 0.6, 1, LEFT]);
  tap(192, 205);
  expect(sent).toEqual(["mousedown 201,205 1", "mouseup 201,205 0"]);
  sent.length = 0;
  tap(185, 205); // the axis, where it is dragged too
  tap(185, 390); // nothing else is there
  expect(sent).toEqual([
    "mousedown 185,205 1",
    "mouseup 185,205 0",
    "mousedown 201,390 1",
    "mouseup 201,390 0",
  ]);
});

it("a drag in an open menu scrolls it, and picks nothing", () => {
  areas.value.push(["menu", 0.2, 0.2, 0.4, 0.6, LEFT]);
  touch("touchstart", [100, 200]);
  touch("touchmove", [100, 160]);
  touch("touchend");
  expect(sent).toEqual(["wheel down", "wheel down"]);
});

it("two fingers zoom and move", () => {
  touch("touchstart", [100, 100]);
  touch("touchstart", [100, 100], [200, 100]);
  touch("touchmove", [90, 100], [215, 100]);
  touch("touchend");
  expect(sent).toEqual(["mousedown 150,100 2", "wheel up", "wheel up", "mouseup 152.5,100 0"]);
});

it("two fingers at one place are no endless zoom", () => {
  touch("touchstart", [100, 100], [100, 100]);
  touch("touchmove", [95, 100], [105, 100]);
  touch("touchmove", [100, 100], [100, 100]);
  touch("touchend");
  expect(sent).toEqual([
    "mousedown 100,100 2",
    "wheel up",
    "wheel up",
    "wheel down",
    "mouseup 100,100 0",
  ]);
});

it("a tap gives the figure the keyboard, as a click does", () => {
  canvas.tabIndex = 0; // as WGLMakie makes it
  document.body.append(canvas);
  tap(100, 100);
  expect(document.activeElement).toBe(canvas);
  canvas.remove();
});

it("a double tap puts an axis back", () => {
  tap(100, 100);
  tap(100, 100);
  expect(sent.slice(2)).toEqual(["key Control", "mousedown 100,100 1", "mouseup 100,100 0"]);
});
