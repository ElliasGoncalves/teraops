// @vitest-environment node
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { build } from "vite";

// The app runs behind an authenticating proxy (Cloudflare Access): every request, the manifest included, must be
// same-origin and carry the proxy's cookie.
const webRoot = resolve(__dirname, "..");
let outDir = "";
let html = "";

beforeAll(async () => {
  outDir = mkdtempSync(join(tmpdir(), "teraops-build-"));
  await build({ root: webRoot, configFile: join(webRoot, "vite.config.ts"), logLevel: "silent", build: { outDir, emptyOutDir: true } });
  html = readFileSync(join(outDir, "index.html"), "utf8");
}, 120000);

afterAll(() => {
  if (outDir) rmSync(outDir, { recursive: true, force: true });
});

const isSameOrigin = (url: string) => url.startsWith("/") && !url.startsWith("//");

describe("PWA behind an authenticating proxy", () => {
  it("asks for the manifest with credentials in the built index.html", () => {
    const link = html.match(/<link[^>]*rel="manifest"[^>]*>/)?.[0] ?? "";
    expect(link).toContain('href="/manifest.webmanifest"');
    expect(link).toContain('crossorigin="use-credentials"');
  });

  it("references only same-origin files from the built index.html", () => {
    const urls = [...html.matchAll(/(?:href|src)="([^"]+)"/g)].map((m) => m[1]);
    expect(urls.length).toBeGreaterThan(3);
    for (const u of urls) expect(isSameOrigin(u), u).toBe(true);
  });

  it("ships a manifest whose start URL, scope and icons are same-origin and present in the build", () => {
    const manifest = JSON.parse(readFileSync(join(outDir, "manifest.webmanifest"), "utf8"));
    expect(manifest.start_url).toBe("/");
    expect(manifest.scope).toBe("/");
    expect(manifest.id).toBe("/");
    for (const icon of manifest.icons as { src: string }[]) {
      expect(isSameOrigin(icon.src), icon.src).toBe(true);
      expect(() => readFileSync(join(outDir, icon.src))).not.toThrow();
    }
  });

  it("registers the service worker from the same origin with the root scope, and never caches redirects", () => {
    const push = readFileSync(join(webRoot, "src", "push.ts"), "utf8");
    expect(push).toContain('register("/sw.js", { scope: "/" })');
    const sw = readFileSync(join(outDir, "sw.js"), "utf8");
    expect(sw).toMatch(/resp\.ok && resp\.type === "basic" && !resp\.redirected/);
    for (const m of sw.matchAll(/"(\/[^"]*\.(?:png|svg|webmanifest))"/g)) {
      expect(() => readFileSync(join(outDir, m[1])), m[1]).not.toThrow();
    }
  });
});
