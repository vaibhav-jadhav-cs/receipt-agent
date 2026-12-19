import { useState } from "react";
import UploadDropzone from "../components/UploadDropzone";
import { requestPresignedUpload, uploadFileToS3 } from "../api/client";

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function Upload({ onUploadComplete }) {
  const [selectedFile, setSelectedFile] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState("");
  const [uploadedReceiptId, setUploadedReceiptId] = useState("");

  function handleFileSelected(file) {
    setSelectedFile(file);
    setError("");
    setUploadedReceiptId("");
    setProgress(0);
  }

  async function handleUpload() {
    if (!selectedFile) return;
    setUploading(true);
    setError("");
    setProgress(0);
    setUploadedReceiptId("");

    try {
      const presign = await requestPresignedUpload({
        contentType: selectedFile.type,
        fileSize: selectedFile.size,
        fileName: selectedFile.name,
      });

      await uploadFileToS3(presign.uploadUrl, selectedFile, (pct) => {
        setProgress(pct);
      });

      setUploadedReceiptId(presign.receiptId);
      setSelectedFile(null);
    } catch (err) {
      setError(err.message || "Failed to upload receipt.");
    } finally {
      setUploading(false);
    }
  }

  return (
    <section className="card">
      <h2>Upload Receipt</h2>
      <p className="muted">
        Upload a photo or PDF of a receipt or invoice. Files are uploaded straight to S3.
      </p>

      <UploadDropzone onFileSelected={handleFileSelected} disabled={uploading} />

      {selectedFile && (
        <div className="selected-file">
          <div>
            <strong>{selectedFile.name}</strong>
            <div className="muted">
              {selectedFile.type} &middot; {formatBytes(selectedFile.size)}
            </div>
          </div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={uploading}
            onClick={handleUpload}
          >
            {uploading ? `Uploading (${progress}%)...` : "Upload Receipt"}
          </button>
        </div>
      )}

      {uploading && (
        <div className="progress-track" aria-label="Upload progress">
          <div className="progress-fill" style={{ width: `${progress}%` }} />
        </div>
      )}

      {error && <div className="alert alert-error">{error}</div>}

      {uploadedReceiptId && (
        <div className="alert alert-success">
          <div>
            <strong>Upload complete!</strong> Receipt ID:{" "}
            <code>{uploadedReceiptId}</code>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={onUploadComplete}
          >
            View Receipts
          </button>
        </div>
      )}
    </section>
  );
}
