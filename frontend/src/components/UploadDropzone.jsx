import { useRef, useState } from "react";
import { isHeicOrHeif, isSupportedReceiptFile, MAX_UPLOAD_BYTES } from "../utils/imageCompress";

export function validateReceiptFile(file) {
  if (!file) {
    return "Please select a file.";
  }
  if (isHeicOrHeif(file)) {
    return "HEIC/HEIF photos are not supported directly. Please convert to JPG or PNG.";
  }
  if (!isSupportedReceiptFile(file)) {
    return "Unsupported file type. Allowed formats: JPEG, PNG, or PDF.";
  }
  if (file.size <= 0) {
    return "Selected file is empty.";
  }
  // PDFs cannot be shrunk in browser; enforce 10 MB immediately. Large images (>10 MB) are compressed client-side first.
  const isPdf = String(file.type || "").toLowerCase() === "application/pdf" || String(file.name || "").toLowerCase().endsWith(".pdf");
  if (isPdf && file.size > MAX_UPLOAD_BYTES) {
    return "PDF exceeds the 10 MB limit.";
  }
  return null;
}

export default function UploadDropzone({ onFilesSelected, onFileSelected, disabled }) {
  const inputRef = useRef(null);
  const cameraRef = useRef(null);
  const [isDragging, setIsDragging] = useState(false);
  const [validationError, setValidationError] = useState("");

  function emitFiles(fileList) {
    const incoming = Array.from(fileList || []);
    if (incoming.length === 0) return;

    const accepted = [];
    const errors = [];
    for (const f of incoming) {
      const err = validateReceiptFile(f);
      if (err) errors.push(`${f.name}: ${err}`);
      else accepted.push(f);
    }
    setValidationError(errors.join(" "));
    if (accepted.length > 0) {
      if (typeof onFilesSelected === "function") {
        onFilesSelected(accepted);
      } else if (typeof onFileSelected === "function") {
        onFileSelected(accepted[0]);
      }
    }
  }

  return (
    <div>
      <div
        role="button"
        tabIndex={disabled ? -1 : 0}
        className={`dropzone ${isDragging ? "dropzone-active" : ""} ${
          disabled ? "dropzone-disabled" : ""
        }`}
        onClick={() => !disabled && inputRef.current?.click()}
        onKeyDown={(e) => {
          if (!disabled && (e.key === "Enter" || e.key === " ")) {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setIsDragging(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          setIsDragging(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragging(false);
          if (!disabled) emitFiles(e.dataTransfer.files);
        }}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept=".jpg,.jpeg,.png,.pdf,image/jpeg,image/png,application/pdf"
          onChange={(e) => {
            emitFiles(e.target.files);
            e.target.value = "";
          }}
          disabled={disabled}
          hidden
        />
        <p className="dropzone-title">Drag &amp; drop up to 20 receipts, paste screenshot (Ctrl+V), or browse</p>
        <p className="dropzone-subtitle">
          Photos are EXIF-corrected and compressed cleanly before uploading to S3
        </p>
        <p className="dropzone-hint">JPEG, PNG, or PDF &middot; Max 10 MB per final upload</p>
      </div>

      <div className="button-row" style={{ marginTop: "0.75rem" }}>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          disabled={disabled}
          onClick={() => cameraRef.current?.click()}
        >
          Take photo
        </button>
        <input
          ref={cameraRef}
          type="file"
          accept="image/*"
          capture="environment"
          onChange={(e) => {
            emitFiles(e.target.files);
            e.target.value = "";
          }}
          disabled={disabled}
          hidden
        />
      </div>

      {validationError && (
        <p className="alert alert-error" role="alert" style={{ marginTop: "0.65rem" }}>
          {validationError}
        </p>
      )}
    </div>
  );
}
