/**
 * Browser-side EXIF-aware image compression, 90-degree rotation, and SHA-256 hashing.
 * Pure Web APIs with injectable hooks so Node tests can exercise compression branches.
 */

export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024; // 10 MB
export const SKIP_COMPRESS_MAX_BYTES = 800 * 1024; // 800 KB
export const MAX_CLIENT_IMAGE_DIM = 2000;
export const CLIENT_JPEG_QUALITY = 0.85;

export function isHeicOrHeif(file) {
  const name = String(file?.name || "").toLowerCase();
  const type = String(file?.type || "").toLowerCase();
  return (
    type === "image/heic" ||
    type === "image/heif" ||
    name.endsWith(".heic") ||
    name.endsWith(".heif")
  );
}

export function isSupportedReceiptFile(file) {
  if (!file) return false;
  const type = String(file.type || "").toLowerCase();
  if (type === "application/pdf" || type === "image/jpeg" || type === "image/png") {
    return true;
  }
  const name = String(file.name || "").toLowerCase();
  return /\.(jpe?g|png|pdf)$/.test(name);
}

export async function computeSha256Hex(blobOrBuffer, cryptoSubtle = globalThis.crypto?.subtle) {
  if (!cryptoSubtle) {
    throw new Error("Web Crypto API (crypto.subtle) is unavailable in this browser.");
  }
  const buffer =
    blobOrBuffer instanceof ArrayBuffer
      ? blobOrBuffer
      : await blobOrBuffer.arrayBuffer();
  const hashBuffer = await cryptoSubtle.digest("SHA-256", buffer);
  const bytes = new Uint8Array(hashBuffer);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function defaultDecodeImage(file) {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
      return {
        source: bitmap,
        width: bitmap.width,
        height: bitmap.height,
        close: () => bitmap.close?.(),
      };
    } catch {
      // Fallback to HTMLImageElement below
    }
  }
  if (typeof Image === "undefined" || typeof URL === "undefined") {
    throw new Error("Image decoding is unavailable.");
  }
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Could not decode image."));
      el.src = url;
    });
    return {
      source: img,
      width: img.naturalWidth || img.width,
      height: img.naturalHeight || img.height,
      close: () => {},
    };
  } finally {
    URL.revokeObjectURL(url);
  }
}

function defaultCreateCanvas(width, height) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  return canvas;
}

function defaultCanvasToBlob(canvas, mimeType, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => {
        if (blob) resolve(blob);
        else reject(new Error("Failed to encode compressed JPEG."));
      },
      mimeType,
      quality
    );
  });
}

/**
 * Prepare a file for upload:
 * - PDFs pass through unchanged.
 * - HEIC/HEIF rejected with a clear message asking for JPG/PNG.
 * - Images are rotated (if requested), EXIF-oriented, resized (<=2000px longest side, never upscaled),
 *   flattened onto white, and encoded as JPEG ~0.85 unless <800 KB & <=2000px & unrotated,
 *   or if compressed output is not smaller (when unrotated).
 */
export async function prepareFileForUpload(
  file,
  {
    rotationDegrees = 0,
    decodeImageFn = defaultDecodeImage,
    createCanvasFn = defaultCreateCanvas,
    canvasToBlobFn = defaultCanvasToBlob,
  } = {}
) {
  if (!file) {
    throw new Error("No file provided.");
  }
  if (isHeicOrHeif(file)) {
    throw new Error("HEIC/HEIF photos cannot be processed directly. Please convert to JPG or PNG.");
  }

  const normalizedRot = ((Number(rotationDegrees) % 360) + 360) % 360;
  const origType = String(file.type || "").toLowerCase();
  const isPdf = origType === "application/pdf" || String(file.name || "").toLowerCase().endsWith(".pdf");

  if (isPdf) {
    if (file.size <= 0 || file.size > MAX_UPLOAD_BYTES) {
      throw new Error("PDF exceeds the 10 MB upload limit.");
    }
    return {
      blob: file,
      contentType: "application/pdf",
      fileName: file.name || "receipt.pdf",
      originalSize: file.size,
      finalSize: file.size,
      compressed: false,
      skippedReason: "pdf_untouched",
    };
  }

  let decoded;
  try {
    decoded = await decodeImageFn(file);
  } catch {
    throw new Error("Unable to decode image (for HEIC/HEIF files, please export as JPG or PNG).");
  }

  try {
    const srcW = decoded.width;
    const srcH = decoded.height;
    const srcLongest = Math.max(srcW, srcH);

    // Skip compression when already < 800 KB, <= 2000px longest side, and no manual rotation needed
    if (
      normalizedRot === 0 &&
      file.size < SKIP_COMPRESS_MAX_BYTES &&
      srcLongest <= MAX_CLIENT_IMAGE_DIM
    ) {
      if (file.size > MAX_UPLOAD_BYTES) {
        throw new Error("Image exceeds the 10 MB upload limit.");
      }
      const fallbackType = origType === "image/png" ? "image/png" : "image/jpeg";
      return {
        blob: file,
        contentType: fallbackType,
        fileName: file.name || "receipt.jpg",
        originalSize: file.size,
        finalSize: file.size,
        compressed: false,
        skippedReason: "already_small",
      };
    }

    const rotatedSwap = normalizedRot === 90 || normalizedRot === 270;
    const targetRawW = rotatedSwap ? srcH : srcW;
    const targetRawH = rotatedSwap ? srcW : srcH;
    const longest = Math.max(targetRawW, targetRawH);
    const scale = longest > MAX_CLIENT_IMAGE_DIM ? MAX_CLIENT_IMAGE_DIM / longest : 1;
    const outW = Math.max(1, Math.round(targetRawW * scale));
    const outH = Math.max(1, Math.round(targetRawH * scale));

    const canvas = createCanvasFn(outW, outH);
    const ctx = canvas.getContext("2d");
    // Flatten transparent PNGs / rotated edges onto solid white background
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, outW, outH);
    ctx.save();
    ctx.translate(outW / 2, outH / 2);
    if (normalizedRot !== 0) {
      ctx.rotate((normalizedRot * Math.PI) / 180);
    }
    const drawW = rotatedSwap ? outH : outW;
    const drawH = rotatedSwap ? outW : outH;
    ctx.drawImage(decoded.source, -drawW / 2, -drawH / 2, drawW, drawH);
    ctx.restore();

    const jpegBlob = await canvasToBlobFn(canvas, "image/jpeg", CLIENT_JPEG_QUALITY);

    // Keep original if unrotated & <=2000px and compressed result is not smaller
    if (
      normalizedRot === 0 &&
      srcLongest <= MAX_CLIENT_IMAGE_DIM &&
      jpegBlob.size >= file.size &&
      file.size <= MAX_UPLOAD_BYTES
    ) {
      const keepType = origType === "image/png" ? "image/png" : "image/jpeg";
      return {
        blob: file,
        contentType: keepType,
        fileName: file.name || "receipt.jpg",
        originalSize: file.size,
        finalSize: file.size,
        compressed: false,
        skippedReason: "original_smaller",
      };
    }

    if (jpegBlob.size > MAX_UPLOAD_BYTES) {
      throw new Error("Compressed image still exceeds the 10 MB limit. Please capture a lower resolution photo.");
    }

    const baseName = (file.name || "receipt").replace(/\.[^.]+$/, "");
    return {
      blob: jpegBlob,
      contentType: "image/jpeg",
      fileName: `${baseName}.jpg`,
      originalSize: file.size,
      finalSize: jpegBlob.size,
      compressed: true,
      skippedReason: null,
    };
  } finally {
    decoded.close?.();
  }
}
