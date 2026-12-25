// The textures a phone's graphics can read (`float_textures.js` of the Julia runtime
// package), on a stand-in for WebGL that notes how each texture is stored.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, expect, it, vi } from "vitest";

const script = readFileSync(
  resolve(__dirname, "../../../../julia_runtime/Makker/src/float_textures.js"),
  "utf-8",
);
const [NEAREST, LINEAR, RED, FLOAT] = [0x2600, 0x2601, 0x1903, 0x1406];
const [MIN, MAG, TEXTURE_2D] = [0x2801, 0x2800, 0x0de1];
const [R32F, R16F, RGBA8, RGBA32F, RGBA16F] = [0x822e, 0x822d, 0x8058, 0x8814, 0x881a];

/** A graphics context, with or without the extension that smooths 32-bit floats. */
function graphics(smooths: boolean) {
  class Context {
    texture = { format: 0, fixed: false, filters: new Map<number, number>(), data: null as unknown };
    getExtension(name: string) {
      return smooths && name === "OES_texture_float_linear" ? {} : null;
    }
    getParameter() {
      return this.texture;
    }
    getTexParameter(_target: number, name: number) {
      return this.texture.filters.get(name);
    }
    texParameteri(_target: number, name: number, value: number) {
      this.texture.filters.set(name, value);
    }
    texStorage2D(_target: number, _levels: number, format: number) {
      Object.assign(this.texture, { format, fixed: true });
    }
    texStorage3D() {}
    texImage2D(...all: unknown[]) {
      if (this.texture.fixed) throw new Error("its format is fixed");
      expect(all.slice(3, 6)).toEqual([(all.at(-1) as Float32Array).length, 1, 0]);
      Object.assign(this.texture, { format: all[2], data: all.at(-1) });
    }
    texImage3D() {}
    texSubImage2D(...all: unknown[]) {
      if (this.texture.format) this.texture.data = all.at(-1);
    }
    texSubImage3D() {}
    /** What three.js does for a texture's data; the storage is asked for once. */
    upload(data: Float32Array, filter = LINEAR, format = R32F, first = true) {
      for (const name of [MIN, MAG]) this.texParameteri(TEXTURE_2D, name, filter);
      if (first) this.texStorage2D(TEXTURE_2D, 1, format);
      this.texSubImage2D(TEXTURE_2D, 0, 0, 0, data.length, 1, RED, FLOAT, data);
    }
  }
  Object.assign(Context.prototype, {
    NEAREST, TEXTURE_2D, TEXTURE_3D: 0x806f, TEXTURE_BINDING_2D: 0x8069, TEXTURE_BINDING_3D: 0x806a,
    TEXTURE_MIN_FILTER: MIN, TEXTURE_MAG_FILTER: MAG, R32F, R16F,
    RG32F: 0x8230, RG16F: 0x822f, RGB32F: 0x8815, RGB16F: 0x881b, RGBA32F, RGBA16F,
  });
  vi.stubGlobal("WebGL2RenderingContext", Context);
  // Each view of a figure runs it, in one page.
  for (let i = 0; i < 2; i++) (0, eval)(`(${script}\n)()`);
  return new Context();
}

afterEach(() => vi.unstubAllGlobals());

const small = new Float32Array([0, -5.4, 12.6]);
const pressure = new Float32Array([1.5e7, 2e7]);

it("keeps a smoothed float texture as 16-bit floats, with its data", () => {
  const gl = graphics(false);
  gl.upload(small);
  expect(gl.texture).toMatchObject({ format: R16F, data: small });
  expect(gl.texture.filters.get(MAG)).toBe(LINEAR);
});

it.each([
  ["too large", pressure],
  ["too small", new Float32Array([1e-13, 5e-13])],
  ["too close to each other", new Float32Array([2000, 2000.4])],
])("shows values that are %s for 16 bits unsmoothed, also when they change", (_, data) => {
  const gl = graphics(false);
  gl.upload(data);
  expect(gl.texture).toMatchObject({ format: R32F, data });
  gl.upload(data, LINEAR, R32F, false);
  expect([...gl.texture.filters.values()]).toEqual([NEAREST, NEAREST]);
});

it("follows data that outgrows 16 bits, and that fits them again", () => {
  const gl = graphics(false);
  gl.upload(small);
  gl.upload(pressure, LINEAR, R32F, false);
  expect(gl.texture).toMatchObject({ format: R32F, data: pressure });
  expect(gl.texture.filters.get(MAG)).toBe(NEAREST);
  gl.upload(small, LINEAR, R32F, false);
  expect(gl.texture).toMatchObject({ format: R16F, data: small });
  expect(gl.texture.filters.get(MAG)).toBe(LINEAR);
});

it("keeps colours smoothed, however close", () => {
  const gl = graphics(false);
  const greys = new Float32Array([1, 1, 1, 1, 0.95, 0.95, 0.95, 1]);
  gl.upload(greys, LINEAR, RGBA32F);
  expect(gl.texture.format).toBe(RGBA16F);
});

it("leaves the rest alone: what is not smoothed, not floats, or smoothed by the device", () => {
  let gl = graphics(false);
  gl.upload(small, NEAREST);
  expect(gl.texture.format).toBe(R32F);
  gl = graphics(false);
  gl.upload(small, LINEAR, RGBA8);
  expect(gl.texture.format).toBe(RGBA8);
  gl = graphics(true);
  gl.upload(small);
  expect(gl.texture.format).toBe(R32F);
});
