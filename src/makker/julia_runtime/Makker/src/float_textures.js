// Float textures where the graphics cannot smooth them. WGLMakie keeps its letters, colour
// maps and volumes in textures of 32-bit floats with linear sampling. WebGL has that
// only as an extension, OES_texture_float_linear, which an iPhone and many other phones
// lack: such a texture reads as 0 there, and a figure has no text and wrong colours.
// Textures of 16-bit floats are smoothed everywhere and take the same data, so data that
// survives it is kept as those. The rest (a pressure in Pa, a permeability in m²) keeps
// its 32 bits and is shown unsmoothed.
() => {
    const gl = window.WebGL2RenderingContext?.prototype;
    if (!gl || gl.makkerFloats) return;
    gl.makkerFloats = true;
    const HALF = new Map([
        [gl.R32F, gl.R16F], [gl.RG32F, gl.RG16F], [gl.RGB32F, gl.RGB16F], [gl.RGBA32F, gl.RGBA16F],
    ]);
    const LARGEST = 65504;
    const SHADES = 256; // told apart between the least and the largest value
    const FILTERS = [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER];

    /** Whether 16 bits hold `data`: values that are not too large, and, where they are
     *  not colours, not too close to each other for the 11 digits (binary) that are kept. */
    const survives = (data, format) => {
        let least = Infinity, largest = -Infinity;
        for (const value of data) {
            if (value < least) least = value; // neither for a NaN
            if (value > largest) largest = value;
        }
        const size = Math.max(-least, largest);
        if (size > LARGEST) return false;
        const step = 2 ** Math.max(Math.floor(Math.log2(size)) - 10, -24);
        return format !== gl.R32F || step * SHADES <= largest - least;
    };

    // The textures to smooth: the format asked for, and the one each level has.
    // `texStorage` would fix that for good, while later data may need the other.
    const kept = new WeakMap();
    for (const [store, fill, image, target, binding] of [
        ["texStorage2D", "texSubImage2D", "texImage2D", gl.TEXTURE_2D, gl.TEXTURE_BINDING_2D],
        ["texStorage3D", "texSubImage3D", "texImage3D", gl.TEXTURE_3D, gl.TEXTURE_BINDING_3D],
    ]) {
        const [storeAs, fillWith] = [gl[store], gl[fill]];
        gl[store] = function (to, levels, format, ...size) {
            const smoothed = to === target && HALF.has(format)
                && !this.getExtension("OES_texture_float_linear")
                && FILTERS.some((name) => this.getTexParameter(to, name) !== this.NEAREST);
            if (smoothed) kept.set(this.getParameter(binding), { format, has: [] });
            else storeAs.call(this, to, levels, format, ...size);
        };
        // three.js gives a texture all of its data at once: where it starts (0), its
        // size, and how the data is laid out.
        gl[fill] = function (to, level, ...rest) {
            const texture = to === target ? kept.get(this.getParameter(binding)) : null;
            if (!texture) return fillWith.call(this, to, level, ...rest);
            const [layout, type, data] = rest.splice(-3);
            const half = survives(data, texture.format);
            const format = half ? HALF.get(texture.format) : texture.format;
            // At each new data: three.js has just asked for smoothing again.
            if (!half) FILTERS.forEach((name) => this.texParameteri(to, name, this.NEAREST));
            if (texture.has[level] === format) fillWith.call(this, to, level, ...rest, layout, type, data);
            else this[image](to, level, format, ...rest.slice(rest.length / 2), 0, layout, type, data);
            texture.has[level] = format;
        };
    }
}
