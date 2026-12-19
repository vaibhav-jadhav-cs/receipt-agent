const GSTIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const GSTIN_RE = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;

export function validateExpenseForm(form) {
  const errors = {};

  if (!form.vendorName || !form.vendorName.trim()) {
    errors.vendorName = "Vendor name is required.";
  }

  if (!form.invoiceDate || !form.invoiceDate.trim()) {
    errors.invoiceDate = "Invoice date is required (yyyy-mm-dd).";
  } else if (!/^\d{4}-\d{2}-\d{2}$/.test(form.invoiceDate.trim())) {
    errors.invoiceDate = "Use yyyy-mm-dd format.";
  } else {
    const d = new Date(`${form.invoiceDate.trim()}T00:00:00Z`);
    if (Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== form.invoiceDate.trim()) {
      errors.invoiceDate = "Enter a valid calendar date.";
    }
  }

  if (form.total === "" || form.total === null || form.total === undefined) {
    errors.total = "Total amount is required.";
  } else if (!/^-?\d+(?:\.\d+)?$/.test(String(form.total).trim())) {
    errors.total = "Enter a valid decimal amount.";
  } else if (Number(form.total) <= 0) {
    errors.total = "Total amount must be greater than zero.";
  }

  for (const field of ["subtotal", "tax"]) {
    const val = form[field];
    if (val !== "" && val !== null && val !== undefined) {
      if (!/^-?\d+(?:\.\d+)?$/.test(String(val).trim())) {
        errors[field] = "Enter a valid decimal amount.";
      }
    }
  }

  for (const field of ["taxableValue", "cgst", "sgst", "igst", "cess"]) {
    const val = form[field];
    if (val !== "" && val !== null && val !== undefined) {
      const trimmed = String(val).trim();
      if (!/^\d+(?:\.\d{1,2})?$/.test(trimmed)) {
        errors[field] = "Enter a non-negative amount with up to 2 decimal places.";
      }
    }
  }

  if (form.gstin && form.gstin.trim()) {
    const g = form.gstin.trim().toUpperCase();
    if (!GSTIN_RE.test(g)) {
      errors.gstin = "GSTIN must be 15 characters (e.g. 27AAPFU0939F1ZV).";
    } else {
      const stateNum = Number(g.slice(0, 2));
      if (stateNum < 1 || stateNum > 38) {
        errors.gstin = "GSTIN state code must be between 01 and 38.";
      } else {
        let sum = 0;
        for (let i = 0; i < 14; i += 1) {
          const idx = GSTIN_ALPHABET.indexOf(g[i]);
          const factor = i % 2 === 1 ? 2 : 1;
          const prod = idx * factor;
          sum += Math.floor(prod / 36) + (prod % 36);
        }
        const expected = GSTIN_ALPHABET[(36 - (sum % 36)) % 36];
        if (g[14] !== expected) {
          errors.gstin = `Invalid GSTIN checksum character (expected ${expected}).`;
        }
      }
    }
  }

  return errors;
}
