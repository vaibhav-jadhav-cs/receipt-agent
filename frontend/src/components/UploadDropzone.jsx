import { useRef, useState } from "react";

const ALLOWED_TYPES = new Set(["image/jpeg", "image/png", "application/pdf"]);
const MAX_SIZE_BYTES = 10 * 1024 * 1024; // 10 MB

export function validateReceiptFile(file) {
  if (!file) {
    return "Please select a file.";
  }
  if (!ALLOWED_TYPES.has(file.type)) {
    return "Unsupported file type. Allowed formats: JPEG, PNG, or PDF.";
  }
  if (file.size <= 0 || file.size > MAX_SIZE_BYTES) {
    return "File size must be between 1 byte and 10 MB.";
  }
  return null;
}

export default function UploadDropzone({ onFileSelected, disabled }) {
  const inputRef = useRef(null);
  const [isDragging, setIsDragging] = useState(false);
  const [validationError, setValidationError] = useState("");

  function handleCandidateFile(file) {
    const error = validateReceiptFile(file);
    if (error) {
      setValidationError(error);
      return;
    }
    setValidationError("");
    onFileSelected(file);
  }

  function handleDragOver(event) {
    event.preventDefault();
    if (!disabled) {
      setIsDragging(true);
    }
  }

  function handleDragLeave(event) {
    event.preventDefault();
    setIsDragging(false);
  }

  function handleDrop(event) {
    event.preventDefault();
    setIsDragging(false);
    if (disabled) return;
    const file = event.dataTransfer.files?.[0];
    if (file) {
      handleCandidateFile(file);
    }
  }

  function handleChange(event) {
    const file = event.target.files?.[0];
    if (file) {
      handleCandidateFile(file);
    }
    event.target.value = "";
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
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        <input
          ref={inputRef}
          type="file"
          accept=".jpg,.jpeg,.png,.pdf,image/jpeg,image/png,application/pdf"
          onChange={handleChange}
          disabled={disabled}
          hidden
        />
        <p className="dropzone-title">Drag and drop your receipt here</p>
        <p className="dropzone-subtitle">or click to browse from your device</p>
        <p className="dropzone-hint">JPEG, PNG, or PDF &middot; Max 10 MB</p>
      </div>
      {validationError && <p className="alert alert-error">{validationError}</p>}
    </div>
  );
}
