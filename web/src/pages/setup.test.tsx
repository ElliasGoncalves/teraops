import { afterEach, describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AuthProvider } from "../auth";
import { Setup } from "./Setup";
import { mockFetch, renderWithRouter } from "../test-utils";

afterEach(() => vi.unstubAllGlobals());

const PASSWORD = "correct horse battery staple";
const START = {
  enrolment_token: "tok-new", totp_secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/TeraOps:admin?secret=JBSWY3DPEHPK3PXP",
  expires_at: new Date(Date.now() + 30 * 60000).toISOString(),
};
const unauth = { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "no" } } };

function status(over: Record<string, unknown> = {}) {
  return { body: { data: { setup_required: true, allowed_here: true, enrolment_pending: false, pending_username: null,
    enrolment_expired: null, ...over } } };
}

async function fillAccount() {
  await userEvent.type(screen.getByLabelText("Password (at least 12 characters)"), PASSWORD);
  await userEvent.type(screen.getByLabelText("Repeat password"), PASSWORD);
}

describe("Setup with an interrupted 2FA enrolment", () => {
  it("offers to restart the enrolment and asks the restart endpoint for a new secret", async () => {
    const calls = mockFetch({
      "GET /v1/auth/me": unauth,
      "GET /v1/setup/status": status({ enrolment_pending: true, pending_username: "owner", enrolment_expired: true }),
      "POST /v1/setup/restart-enrolment": { body: { data: START } },
    });
    renderWithRouter(<AuthProvider><Setup /></AuthProvider>, "/setup");
    expect(await screen.findByText("Restart 2FA enrolment.")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("and the enrolment expired");
    expect(screen.getByLabelText("Username")).toHaveValue("owner");
    await fillAccount();
    await userEvent.click(screen.getByRole("button", { name: "Restart enrolment" }));
    expect(await screen.findByLabelText("Code")).toBeInTheDocument();
    expect(screen.getByText(/This QR code is valid until/)).toBeInTheDocument();
    const restart = calls.find((c) => c.url === "/v1/setup/restart-enrolment")!;
    expect(JSON.parse(String(restart.init.body))).toEqual({ username: "owner", password: PASSWORD });
    expect(calls.some((c) => c.url === "/v1/setup/start")).toBe(false);
  });

  it("goes back to restart when the code arrives after the enrolment expired", async () => {
    const calls = mockFetch({
      "GET /v1/auth/me": unauth,
      "GET /v1/setup/status": status(),
      "POST /v1/setup/start": { body: { data: START } },
      "POST /v1/setup/complete": { status: 422, body: { error: { code: "VALIDATION_ERROR",
        message: "Enrolment expired; reload setup and restart the enrolment" } } },
      "POST /v1/setup/restart-enrolment": { body: { data: { ...START, enrolment_token: "tok-2" } } },
    });
    renderWithRouter(<AuthProvider><Setup /></AuthProvider>, "/setup");
    await screen.findByText("Create the admin account.");
    await fillAccount();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await userEvent.type(await screen.findByLabelText("Code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Verify and create account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enrolment expired");
    expect(screen.getByText("Restart 2FA enrolment.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Restart enrolment" }));
    expect(await screen.findByLabelText("Code")).toHaveValue("");
    expect(calls.filter((c) => c.url === "/v1/setup/restart-enrolment")).toHaveLength(1);
  });
});
