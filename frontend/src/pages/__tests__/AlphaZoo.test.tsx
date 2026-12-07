import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { AlphaZoo } from "../AlphaZoo";
import { clearAnalysisState } from "@/hooks/useAnalysisState";
const mock = vi.hoisted(() => ({ job: vi.fn(), submit: vi.fn(), list: vi.fn(), detail: vi.fn(), readiness: vi.fn(), setFormError: vi.fn() }));
vi.mock("@/hooks/useAlphaJob", () => ({ useAlphaJob: mock.job }));
vi.mock("@/hooks/useChartLifecycle", () => ({ useChartLifecycle: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { getAlphaReadiness: mock.readiness, listAlphas: mock.list, getAlpha: mock.detail } }));
const READINESS = { universes: { sp500: { ready: true, reason: "public_data", metadata_tag: "equity_us" }, tsx60: { ready: false, reason: "single_asset", metadata_tag: "equity_ca" } }, zoo_counts: { alpha101: 101 } };
const SINGLE_ASSET = "tsx60 is one asset; cross-sectional IC needs a stock universe. Choose one of the stock universes.";
const COMPARE_DRAFT = "alpha-compare:alpha101_001, alpha101_002";
beforeEach(() => {
  for (const key of ["alpha-bench:alpha101:alpha101_001", "alpha-bench:alpha101:", "alpha-browse", COMPARE_DRAFT]) clearAnalysisState(key);
  vi.clearAllMocks();
  mock.readiness.mockResolvedValue(READINESS);
  mock.list.mockResolvedValue({ status: "ok", alphas: [], total: 0, returned: 0, truncated: false });
  mock.job.mockReturnValue({ status: "idle", jobId: null, progress: null, result: null, formError: null, busy: false, submit: mock.submit, reconnect: vi.fn(), setFormError: mock.setFormError });
});
const page = () => render(<MemoryRouter initialEntries={["/alpha-zoo/bench?zoo=alpha101&alpha_id=alpha101_001&universe=sp500"]}><AlphaZoo /></MemoryRouter>);
it("describes and submits only the selected factor", async () => {
  page();
  expect(screen.getByRole("heading", { name: "Evaluate this factor" })).toBeInTheDocument();
  expect(screen.getByText("Selected factor: alpha101_001. Only this factor will be evaluated.")).toBeInTheDocument();
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", alpha_id: "alpha101_001", universe: "sp500", period: "2020-2025", top: 5 });
});
it("explains how to recover when all selected factors were skipped", async () => {
  mock.job.mockReturnValue({ ...mock.job(), status: "done", result: { alive: 0, reversed: 0, dead: 0, skipped: 1, n_alphas_tested: 0, top5_by_ir: [], dead_examples: [], by_theme: {} } });
  page();
  expect(screen.getByRole("alert")).toHaveTextContent("No factors could be evaluated. Try a longer history");
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
});

const renderAt = (path: string) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/alpha-zoo" element={<AlphaZoo />} />
      <Route path="/alpha-zoo/bench" element={<AlphaZoo />} />
      <Route path="/alpha-zoo/compare" element={<AlphaZoo />} />
      <Route path="/alpha-zoo/:alphaId" element={<AlphaZoo />} />
    </Routes>
  </MemoryRouter>,
);

const optionValues = (select: HTMLElement) => [...select.querySelectorAll("option")].map((option) => option.value);

it("offers a second readiness-listed benchmark alongside the US one and submits the selection", async () => {
  renderAt("/alpha-zoo/bench");
  const universe = screen.getByLabelText("Universe");
  expect(universe).toHaveValue("sp500");
  // The readiness registry is the only universe list: a second market shows up
  // as its own option, disabled while it reports itself unavailable.
  expect(await screen.findByRole("option", { name: "tsx60" })).toBeDisabled();
  expect(optionValues(universe)).toEqual(["sp500", "tsx60"]);
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", universe: "sp500", period: "2020-2025", top: 5 });
});

it("prefills US links and retains the selected factor in the request", async () => {
  renderAt("/alpha-zoo/bench?zoo=alpha101&alpha_id=alpha101_001&universe=sp500");
  expect(screen.getByLabelText("Universe")).toHaveValue("sp500");
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", alpha_id: "alpha101_001", universe: "sp500", period: "2020-2025", top: 5 });
});

it("submits comparisons without changing existing comparison defaults", async () => {
  renderAt("/alpha-zoo/compare?ids=alpha101_001,alpha101_002");
  expect(screen.getByLabelText("Universe")).toHaveValue("sp500");
  await screen.findByRole("option", { name: "tsx60" });
  fireEvent.click(screen.getByRole("button", { name: "Compare" }));
  expect(mock.submit).toHaveBeenCalledWith({ alpha_ids: ["alpha101_001", "alpha101_002"], universe: "sp500", period: "2020-2025", sort: "ir" });
});

it.each([
  [["equity_us"], "sp500"],
  [["equity_us", "equity_ca"], "sp500"],
])("uses the appropriate browse shortcut for %j", async (universes, expected) => {
  mock.list.mockResolvedValue({ status: "ok", alphas: [{ id: "alpha101_001", zoo: "alpha101", theme: ["reversal"], universe: universes }], total: 1, returned: 1, truncated: false });
  renderAt("/alpha-zoo");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select alpha101_001 for compare" }));
  const link = screen.getByRole("link", { name: /Evaluate selected/ });
  expect(link).toHaveAttribute("href", `/alpha-zoo/bench?alpha_id=alpha101_001&zoo=alpha101&universe=${expected}`);
});

it("maps detail metadata to its benchmark panel", async () => {
  mock.detail.mockResolvedValue({ status: "ok", alpha: { id: "alpha101_001", zoo: "alpha101", meta: { universe: ["equity_us"] } }, source_code: "# synthetic detail fixture" });
  renderAt("/alpha-zoo/alpha101_001");
  fireEvent.click(await screen.findByRole("button", { name: "Evaluate this factor" }));
  expect(await screen.findByLabelText("Universe")).toHaveValue("sp500");
  expect(screen.getByText("Selected factor: alpha101_001. Only this factor will be evaluated.")).toBeInTheDocument();
});

it("maps detail metadata through readiness, so a new benchmark needs no frontend table", async () => {
  mock.readiness.mockResolvedValue({ universes: { sp500: { ready: true, reason: "public_data", metadata_tag: "equity_us" }, tsx60: { ready: true, reason: "public_data", metadata_tag: "equity_ca" } }, zoo_counts: { alpha101: 101 } });
  mock.detail.mockResolvedValue({ status: "ok", alpha: { id: "alpha101_001", zoo: "alpha101", meta: { universe: ["equity_us", "equity_ca"] } }, source_code: "# synthetic detail fixture" });
  renderAt("/alpha-zoo/alpha101_001");
  fireEvent.click(await screen.findByRole("button", { name: "Evaluate this factor" }));
  expect(await screen.findByLabelText("Universe")).toHaveValue("sp500");
});

it("uses the translated benchmark label in completed results", async () => {
  mock.job.mockReturnValue({ ...mock.job(), status: "done", request: { universe: "sp500", period: "2024-2025" }, result: { alive: 1, reversed: 0, dead: 0, n_alphas_tested: 1, top5_by_ir: [], dead_examples: [], by_theme: {} } });
  renderAt("/alpha-zoo/bench?universe=sp500");
  expect(screen.getByText(/S&P 500 \(US\).*2024-2025/)).toBeInTheDocument();
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
});

it("lists exactly the universes the readiness endpoint returns, in its order", async () => {
  mock.readiness.mockResolvedValue({ universes: { sp500: { ready: true, reason: "public_data", metadata_tag: "equity_us" }, tsx60: { ready: true, reason: "public_data", metadata_tag: "equity_ca" } }, zoo_counts: { alpha101: 101 } });
  renderAt("/alpha-zoo/bench?universe=sp500");
  expect(await screen.findByRole("option", { name: "tsx60" })).toBeEnabled();
  expect(optionValues(screen.getByLabelText("Universe"))).toEqual(["sp500", "tsx60"]);
  fireEvent.change(screen.getByLabelText("Universe"), { target: { value: "tsx60" } });
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", universe: "tsx60", period: "2020-2025", top: 5 });
});

it("shows only the current selection and refuses to submit while readiness is pending", async () => {
  mock.readiness.mockReturnValue(new Promise(() => {}));
  renderAt("/alpha-zoo/bench?universe=tsx60");
  expect(optionValues(screen.getByLabelText("Universe"))).toEqual(["tsx60"]);
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith("Checking data requirements…");
  expect(mock.submit).not.toHaveBeenCalled();
});

it("does not submit a single-asset universe preselected by a bench link", async () => {
  renderAt("/alpha-zoo/bench?universe=tsx60");
  expect(await screen.findByRole("option", { name: "tsx60" })).toBeDisabled();
  expect(screen.getByLabelText("Universe")).toHaveValue("tsx60");
  // A not-ready universe explains itself without pushing users to Settings for
  // a reason no token can fix.
  expect(screen.queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith(SINGLE_ASSET);
  expect(mock.submit).not.toHaveBeenCalled();
});

it("does not submit a single-asset universe restored from a saved compare draft", async () => {
  sessionStorage.setItem(`vibe-analysis-v1:${COMPARE_DRAFT}`, JSON.stringify({ idsText: "alpha101_001, alpha101_002", universe: "tsx60", period: "2020-2025", sort: "ir" }));
  renderAt("/alpha-zoo/compare?ids=alpha101_001,alpha101_002");
  expect(await screen.findByRole("option", { name: "tsx60" })).toBeDisabled();
  expect(screen.getByLabelText("Universe")).toHaveValue("tsx60");
  fireEvent.click(screen.getByRole("button", { name: "Compare" }));
  expect(mock.setFormError).toHaveBeenCalledWith(SINGLE_ASSET);
  expect(mock.submit).not.toHaveBeenCalled();
});

it("blocks a linked universe the server does not offer", async () => {
  renderAt("/alpha-zoo/bench?universe=nasdaq100");
  const notOffered = "The server does not offer the nasdaq100 universe. Choose another one.";
  expect(await screen.findByText(notOffered)).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "nasdaq100" })).toBeDisabled();
  expect(optionValues(screen.getByLabelText("Universe"))).toEqual(["nasdaq100", "sp500", "tsx60"]);
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith(notOffered);
  expect(mock.submit).not.toHaveBeenCalled();
});

it("leaves the decision to the server when readiness cannot be loaded", async () => {
  mock.readiness.mockRejectedValue(new Error("readiness unavailable"));
  renderAt("/alpha-zoo/bench?universe=sp500");
  await screen.findByText("readiness unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).not.toHaveBeenCalled();
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", universe: "sp500", period: "2020-2025", top: 5 });
});
