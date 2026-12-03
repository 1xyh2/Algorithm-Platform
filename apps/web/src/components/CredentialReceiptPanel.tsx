"use client";

import { useState } from "react";

import { ROLE_LABELS, type CredentialReceiptItem } from "@/lib/types";

export interface ReceiptPayload {
  title: string;
  subtitle?: string;
  items: CredentialReceiptItem[];
  csv: string;
  filename: string;
}

interface CredentialReceiptPanelProps {
  receipt: ReceiptPayload;
  onDismiss: () => void;
}

export function CredentialReceiptPanel({ receipt, onDismiss }: CredentialReceiptPanelProps) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(receipt.csv);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const handleDownload = () => {
    const blob = new Blob([receipt.csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = receipt.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <section
      className="receipt-panel"
      role="status"
      aria-live="polite"
      data-testid="credential-receipt-panel"
    >
      <div className="card-header-row" style={{ marginBottom: 6 }}>
        <div>
          <h2>{receipt.title}</h2>
          <p className="muted-note" style={{ color: "#92400e" }}>
            {receipt.subtitle ??
              "Save these one-time temporary credentials now. Plaintext passwords are never stored and cannot be viewed again."}
          </p>
        </div>
        <div className="row-actions">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void handleCopy()}
            data-testid="receipt-copy-btn"
          >
            {copied ? "Copied CSV" : "Copy CSV"}
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={handleDownload}
            data-testid="receipt-download-btn"
          >
            Download CSV
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={onDismiss}
            data-testid="receipt-dismiss-btn"
          >
            Dismiss
          </button>
        </div>
      </div>

      <div className="receipt-table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Username</th>
              <th>Display Name</th>
              <th>Role</th>
              <th>Temporary Password</th>
              <th>First Login</th>
            </tr>
          </thead>
          <tbody>
            {receipt.items.map((item) => (
              <tr key={`${item.user_id}-${item.username}`} data-testid={`receipt-row-${item.username}`}>
                <td className="mono">{item.username}</td>
                <td>{item.display_name}</td>
                <td>{ROLE_LABELS[item.role]}</td>
                <td className="mono" data-testid={`receipt-password-${item.username}`}>
                  {item.temporary_password}
                </td>
                <td>
                  <span className="badge badge-warning">Must change password</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
