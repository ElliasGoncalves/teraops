import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { LineChart } from "./LineChart";
import { DeviceCard } from "./DeviceCard";
import { StepUpDialog } from "./StepUpDialog";
import { device, mockFetch, renderWithRouter } from "../test-utils";

const pts = (base: number): [number, number][] => [[1000, base], [1030, base + 5], [1060, base + 2]];

describe("LineChart", () => {
  it("draws one path per series and a legend only for two or more series", () => {
    const { container, rerender } = render(
      <LineChart title="CPU" step={30} format={(v) => `${v}%`} series={[{ key: "a", label: "CPU", slot: 1, points: pts(10) }]} />,
    );
    expect(container.querySelectorAll("path.series-line")).toHaveLength(1);
    expect(screen.queryByLabelText("Legend")).toBeNull();
    rerender(
      <LineChart title="GPU" step={30} format={(v) => `${v}`} series={[
        { key: "g0", label: "GPU 0", slot: 1, points: pts(60) },
        { key: "g1", label: "GPU 1", slot: 2, points: pts(70) },
      ]} />,
    );
    expect(container.querySelectorAll("path.series-line")).toHaveLength(2);
    expect(screen.getByLabelText("Legend")).toHaveTextContent("GPU 0");
    // colour follows the entity slot
    expect(container.querySelectorAll("path.series-line")[1].getAttribute("stroke")).toBe("var(--series-2)");
  });

  it("breaks the line across gaps", () => {
    const { container } = render(
      <LineChart title="x" step={30} format={String} series={[{ key: "a", label: "a", slot: 1, points: [[0, 1], [30, 2], [600, 3]] }]} />,
    );
    const d = container.querySelector("path.series-line")!.getAttribute("d")!;
    expect(d.match(/M/g)).toHaveLength(2);
  });

  it("offers a table view", async () => {
    render(<LineChart title="x" step={30} format={(v) => `${v} W`} series={[{ key: "a", label: "Power", slot: 1, points: pts(100) }]} />);
    await userEvent.click(screen.getByRole("button", { name: "Table" }));
    expect(screen.getByRole("table")).toHaveTextContent("105 W");
  });

  it("shows a message without data", () => {
    render(<LineChart title="x" step={30} format={String} series={[]} />);
    expect(screen.getByText(/No data/)).toBeInTheDocument();
  });
});

describe("DeviceCard", () => {
  it("shows status, GPUs, power and warnings", () => {
    renderWithRouter(<DeviceCard device={device({ active_alerts: 2, simulated: true, summary: { ...device().summary, gpu_max_temperature_c: 86 } })} />);
    expect(screen.getByText("Online")).toBeInTheDocument();
    expect(screen.getByText("GPU max (5)")).toBeInTheDocument();
    expect(screen.getByText("612 W")).toBeInTheDocument();
    expect(screen.getByText(/86 °C/)).toHaveClass("t-critical");
    expect(screen.getByText("2 alerts")).toBeInTheDocument();
    expect(screen.getByText("2 security updates")).toBeInTheDocument();
    expect(screen.getByText("Simulated")).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAttribute("href", "/devices/dev_00000000000000000001");
  });

  it("marks offline devices", () => {
    renderWithRouter(<DeviceCard device={device({ online: false })} />);
    expect(screen.getByText("Offline")).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveClass("offline");
  });

  it("shows hashrate for rigs", () => {
    renderWithRouter(<DeviceCard device={device({ device_type: "rig", summary: { ...device().summary, hashrate_hs: 250e6 } })} />);
    expect(screen.getByText("250.00 MH/s")).toBeInTheDocument();
  });
});

describe("StepUpDialog", () => {
  it("asks for password and code, then runs the action with the step-up token", async () => {
    document.cookie = "teraops_csrf=csrf-value";
    const calls = mockFetch({
      "POST /v1/auth/step-up": { body: { data: { step_up_token: "stp-token" } } },
    });
    const onConfirmed = vi.fn(async (token: string) => `sent with ${token}`);
    render(
      <StepUpDialog title="Shut down gpu-server" action="shutdown" target="dev_1" confirmLabel="Shut down" danger
        warning="This will shut down gpu-server. It cannot be powered on again remotely until Wake-on-LAN or a smart plug is set up."
        onConfirmed={onConfirmed} onClose={() => {}} />,
    );
    expect(screen.getByRole("note")).toHaveTextContent("cannot be powered on again remotely");
    await userEvent.type(screen.getByLabelText("Password"), "secret password");
    await userEvent.type(screen.getByLabelText("Two-factor code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Shut down" }));
    await waitFor(() => expect(onConfirmed).toHaveBeenCalledWith("stp-token"));
    expect(await screen.findByText("sent with stp-token")).toBeInTheDocument();
    const body = JSON.parse(String(calls[0].init.body));
    expect(body).toEqual({ password: "secret password", totp_code: "123456", action: "shutdown", target: "dev_1" });
    expect((calls[0].init.headers as Record<string, string>)["X-CSRF-Token"]).toBe("csrf-value");
  });

  it("shows the error and does not run the action when step-up fails", async () => {
    mockFetch({
      "POST /v1/auth/step-up": { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "Invalid password or code" } } },
    });
    const onConfirmed = vi.fn();
    render(<StepUpDialog title="Reboot" action="reboot" target="dev_1" confirmLabel="Reboot" warning="w"
      onConfirmed={onConfirmed} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "x" } });
    fireEvent.change(screen.getByLabelText("Two-factor code"), { target: { value: "000000" } });
    fireEvent.click(screen.getByRole("button", { name: "Reboot" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid password or code");
    expect(onConfirmed).not.toHaveBeenCalled();
  });
});
