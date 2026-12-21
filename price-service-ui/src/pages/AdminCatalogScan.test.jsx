import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext.jsx";
import AdminCatalogScan from "./AdminCatalogScan.jsx";

vi.mock("axios");

// jsdom (this test environment) doesn't implement File.text() -- every
// real browser has for years -- so the CSV form's use of the standard
// Blob API needs a FileReader-backed polyfill here, test-only.
if (!File.prototype.text) {
  File.prototype.text = function readAsText() {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsText(this);
    });
  };
}

const ADMIN_ME = {
  email: "admin@b.com",
  role: "admin",
  created_at: "2026-01-01T00:00:00Z",
  mfa_enabled: true,
};
const PLAIN_ME = { ...ADMIN_ME, role: "user" };

const SCAN_SUMMARY = {
  id: "scan-1",
  uploaded_at: "2026-11-01T00:00:00Z",
  label: "Test scan",
  house_name: "steinfels",
  source: "fetch",
  auction_title: "Herbstauktion",
  auction_date: "2026-11-01",
  premium_rate: 0.2,
  row_count: 10,
  skipped_count: 0,
  matched_count: 3,
  needs_review_count: 7,
};

function mockGet({ me, scans }) {
  axios.get.mockImplementation((url) => {
    if (url.includes("/admin/catalog-scans/")) {
      return Promise.resolve({ data: { scans } });
    }
    return me
      ? Promise.resolve({ data: me })
      : Promise.reject({ response: { status: 401 } });
  });
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/admin/catalog-scans"]}>
      <AuthProvider>
        <Routes>
          <Route path="/admin/catalog-scans" element={<AdminCatalogScan />} />
          <Route
            path="/admin/catalog-scans/:scanId"
            element={<p>detail page</p>}
          />
          <Route path="/login" element={<p>login page</p>} />
          <Route path="/search" element={<p>search page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("AdminCatalogScan", () => {
  it("redirects to /login when there is no session", async () => {
    mockGet({ me: null, scans: [] });
    renderPage();
    await screen.findByText("login page");
  });

  it("redirects to /search for a non-admin user", async () => {
    mockGet({ me: PLAIN_ME, scans: [] });
    renderPage();
    await screen.findByText("search page");
  });

  it("shows an empty-state message when there are no scans", async () => {
    mockGet({ me: ADMIN_ME, scans: [] });
    renderPage();
    await screen.findByText(/no scans yet/i);
  });

  it("lists existing scans", async () => {
    mockGet({ me: ADMIN_ME, scans: [SCAN_SUMMARY] });
    renderPage();
    await screen.findByText("Test scan");
    expect(screen.getByRole("cell", { name: "steinfels" })).toBeInTheDocument();
    expect(screen.getByText(/Herbstauktion/)).toBeInTheDocument();
  });

  it("converts a percent premium rate to a 0..1 fraction on fetch submit", async () => {
    mockGet({ me: ADMIN_ME, scans: [] });
    axios.post.mockResolvedValue({
      data: { scan: { id: "new-scan" } },
    });
    renderPage();
    await screen.findByText(/no scans yet/i);

    fireEvent.change(document.getElementById("cs-fetch-auction"), {
      target: { value: "840" },
    });
    fireEvent.change(document.getElementById("cs-fetch-title"), {
      target: { value: "Herbstauktion" },
    });
    fireEvent.change(document.getElementById("cs-fetch-date"), {
      target: { value: "2026-11-01" },
    });
    fireEvent.change(document.getElementById("cs-fetch-premium"), {
      target: { value: "20" },
    });

    fireEvent.click(screen.getAllByRole("button", { name: /start scan/i })[0]);

    await screen.findByText("detail page");
    expect(axios.post).toHaveBeenCalledWith(
      "/v1/admin/catalog-scans/fetch",
      expect.objectContaining({ premium_rate: 0.2 }),
      expect.objectContaining({ withCredentials: true, timeout: 300000 }),
    );
  });

  it("uploads a catalog file as multipart/form-data without a manual Content-Type", async () => {
    mockGet({ me: ADMIN_ME, scans: [] });
    axios.post.mockResolvedValue({ data: { scan: { id: "new-scan" } } });
    renderPage();
    await screen.findByText(/no scans yet/i);

    const file = new File(["%PDF-1.4"], "catalog.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(document.getElementById("cs-file-input"), {
      target: { files: [file] },
    });
    fireEvent.change(document.getElementById("cs-file-title"), {
      target: { value: "Denz Auktion" },
    });
    fireEvent.change(document.getElementById("cs-file-date"), {
      target: { value: "2026-11-15" },
    });
    fireEvent.change(document.getElementById("cs-file-premium"), {
      target: { value: "15" },
    });

    const fileInput = document.getElementById("cs-file-input");
    fireEvent.submit(fileInput.closest("form"));

    await screen.findByText("detail page");
    const [url, body, config] = axios.post.mock.calls[0];
    expect(url).toBe("/v1/admin/catalog-scans/upload-file");
    expect(body).toBeInstanceOf(FormData);
    expect(body.get("auction_title")).toBe("Denz Auktion");
    expect(body.get("premium_rate")).toBe("0.15");
    expect(body.get("file")).toBe(file);
    expect(config.headers?.["Content-Type"]).toBeUndefined();
    // CSRF defense: a custom header forces a browser preflight for a
    // request whose Content-Type (multipart/form-data) can't be
    // changed to do that job itself -- see api.js's own comment.
    expect(config.headers?.["X-Requested-With"]).toBe("XMLHttpRequest");
  });

  it("sends the CSV upload as a raw text/csv body with query params", async () => {
    mockGet({ me: ADMIN_ME, scans: [] });
    axios.post.mockResolvedValue({ data: { scan: { id: "new-scan" } } });
    renderPage();
    await screen.findByText(/no scans yet/i);

    const file = new File(["lot_no,wine\n1,X\n"], "lots.csv", {
      type: "text/csv",
    });
    fireEvent.change(document.getElementById("cs-csv-house"), {
      target: { value: "some house" },
    });
    fireEvent.change(document.getElementById("cs-csv-input"), {
      target: { files: [file] },
    });
    fireEvent.change(document.getElementById("cs-csv-title"), {
      target: { value: "Some auction" },
    });
    fireEvent.change(document.getElementById("cs-csv-date"), {
      target: { value: "2026-12-01" },
    });
    fireEvent.change(document.getElementById("cs-csv-premium"), {
      target: { value: "10" },
    });

    const csvInput = document.getElementById("cs-csv-input");
    fireEvent.submit(csvInput.closest("form"));

    await screen.findByText("detail page");
    const [url, body, config] = axios.post.mock.calls[0];
    expect(url).toBe("/v1/admin/catalog-scans/upload");
    expect(body).toBe("lot_no,wine\n1,X\n");
    expect(config.headers).toEqual({ "Content-Type": "text/csv" });
    expect(config.params).toEqual(
      expect.objectContaining({
        house_name: "some house",
        auction_title: "Some auction",
        auction_date: "2026-12-01",
        premium_rate: 0.1,
      }),
    );
  });

  it("reloads the list and shows a timeout note instead of a hard failure", async () => {
    mockGet({ me: ADMIN_ME, scans: [] });
    axios.post.mockRejectedValue(new Error("timeout of 300000ms exceeded"));
    renderPage();
    await screen.findByText(/no scans yet/i);

    fireEvent.change(document.getElementById("cs-fetch-auction"), {
      target: { value: "840" },
    });
    fireEvent.change(document.getElementById("cs-fetch-title"), {
      target: { value: "Herbstauktion" },
    });
    fireEvent.change(document.getElementById("cs-fetch-date"), {
      target: { value: "2026-11-01" },
    });
    fireEvent.change(document.getElementById("cs-fetch-premium"), {
      target: { value: "20" },
    });
    fireEvent.click(screen.getAllByRole("button", { name: /start scan/i })[0]);

    await screen.findByText(/may still be running/i);
    expect(axios.get).toHaveBeenCalled();
  });

  it("deletes a scan after confirmation", async () => {
    const scans = [SCAN_SUMMARY];
    axios.get.mockImplementation((url) => {
      if (url.includes("/admin/catalog-scans/")) {
        return Promise.resolve({ data: { scans } });
      }
      return Promise.resolve({ data: ADMIN_ME });
    });
    axios.delete.mockImplementation(() => {
      scans.length = 0;
      return Promise.resolve({});
    });
    renderPage();
    await screen.findByText("Test scan");

    fireEvent.click(screen.getByRole("button", { name: /^delete$/i }));
    fireEvent.click(screen.getByRole("button", { name: /yes, delete/i }));

    await screen.findByText(/no scans yet/i);
    expect(axios.delete).toHaveBeenCalledWith(
      "/v1/admin/catalog-scans/scan-1",
      expect.objectContaining({ withCredentials: true }),
    );
  });
});
