// Shared helpers: barcode/QR decoding from photos and the live camera (ZXing), photo shrinking.
const Inv = (() => {
  const F = ZXing.BarcodeFormat;
  const formats = [F.QR_CODE, F.CODE_128, F.CODE_39, F.CODE_93, F.DATA_MATRIX, F.EAN_13, F.UPC_A, F.PDF_417, F.ITF];
  const hints = new Map();
  hints.set(ZXing.DecodeHintType.TRY_HARDER, true);
  hints.set(ZXing.DecodeHintType.POSSIBLE_FORMATS, formats);

  function loadImage(file) {
    return new Promise((res, rej) => {
      const img = new Image();
      img.onload = () => res(img);
      img.onerror = rej;
      img.src = URL.createObjectURL(file);
    });
  }

  function canvasFor(img, maxSide, rotate) {
    const scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
    const w = Math.round(img.naturalWidth * scale), h = Math.round(img.naturalHeight * scale);
    const c = document.createElement('canvas');
    c.width = rotate ? h : w; c.height = rotate ? w : h;
    const ctx = c.getContext('2d', { willReadFrequently: true });
    if (rotate) { ctx.translate(h, 0); ctx.rotate(Math.PI / 2); }
    ctx.drawImage(img, 0, 0, w, h);
    return c;
  }

  function decodeRegion(ctx, x, y, w, h) {
    const d = ctx.getImageData(x, y, w, h).data;
    const lum = new Uint8ClampedArray(w * h);
    for (let i = 0, j = 0; i < lum.length; i++, j += 4) lum[i] = (d[j] * 299 + d[j + 1] * 587 + d[j + 2] * 114) / 1000;
    const reader = new ZXing.MultiFormatReader();
    reader.setHints(hints);
    try {
      const r = reader.decode(new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(new ZXing.RGBLuminanceSource(lum, w, h))));
      return { text: r.getText(), format: F[r.getBarcodeFormat()] };
    } catch (e) { return null; }
  }

  // Labels often carry several barcodes (serial, part number, MAC…): scan the whole photo and overlapping strips.
  async function decodeAllFromFile(file) {
    const img = await loadImage(file);
    const found = new Map();
    for (const rotate of [false, true]) {
      for (const maxSide of [1600, 2600]) {
        const c = canvasFor(img, maxSide, rotate), ctx = c.getContext('2d', { willReadFrequently: true });
        const regions = [[0, 0, c.width, c.height]];
        const bands = 6, bh = Math.round(c.height / bands);
        for (let i = 0; i < bands * 2 - 1; i++) {
          const y = Math.round(i * bh / 2);
          regions.push([0, y, c.width, Math.min(bh * 1.5, c.height - y) | 0]);
        }
        for (const half of [0, 1]) regions.push([half * (c.width >> 1), 0, c.width >> 1, c.height]);
        for (const [x, y, w, h] of regions) {
          if (w < 20 || h < 20) continue;
          const r = decodeRegion(ctx, x, y, w, h);
          if (r && !found.has(r.text)) found.set(r.text, r);
        }
      }
      if (found.size) break;
    }
    return [...found.values()];
  }

  // Resize to max 2000px JPEG before upload (phone photos are often 5-12 MB).
  async function shrinkImage(file, maxSide = 2000) {
    const img = await loadImage(file);
    const c = canvasFor(img, maxSide, false);
    return new Promise(res => c.toBlob(b => res(b || file), 'image/jpeg', 0.88));
  }

  // Live camera scanning (needs https or localhost in most browsers).
  async function startCamera(video, onResult) {
    const reader = new ZXing.BrowserMultiFormatReader(hints, 300);
    await reader.decodeFromVideoDevice(undefined, video, (result) => {
      if (result) { onResult(result.getText()); }
    });
    return reader;
  }

  return { decodeAllFromFile, shrinkImage, startCamera };
})();
