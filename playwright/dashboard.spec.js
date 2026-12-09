const { test, expect } = require("@playwright/test");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");

const staticDir = path.resolve(__dirname, "..", "src", "strands_orbits", "dashboard", "static");
const assets = {
  "/": ["index.html", "text/html; charset=utf-8"],
  "/static/app.js": ["app.js", "text/javascript; charset=utf-8"],
  "/static/style.css": ["style.css", "text/css; charset=utf-8"],
};
const hostile = '<img src=x onerror=alert(1)>';
const fixtures = {
  "/api/plan": {
    rows: [
      {
        command_id: "cmd-1",
        task_kind: "image_capture",
        satellite_id: "SIM-SAT-1",
        status: hostile,
        version: 3,
        failure_code: null,
        ist_key: null,
        simulation_id: "sim-1",
        stale_plan: false,
      },
    ],
  },
  "/api/twins": {
    twins: [
      {
        satellite_id: hostile,
        version: 1,
        status: "unknown",
        uncertain: true,
        battery_percent: null,
        storage_gb: null,
        image_count: null,
        mode: null,
        last_confirmed_command_id: null,
      },
    ],
  },
};
let server;
let baseUrl;
let failApi = false;

function watchPageErrors(page) {
  const errors = [];
  const dialogs = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("dialog", async (dialog) => {
    dialogs.push(dialog.message());
    await dialog.dismiss();
  });
  return { errors, dialogs };
}

test.beforeAll(async () => {
  server = http.createServer((request, response) => {
    const headers = { "Content-Security-Policy": "default-src 'self'", "X-Content-Type-Options": "nosniff" };
    const asset = assets[request.url];
    if (asset) {
      response.writeHead(200, { ...headers, "Content-Type": asset[1] });
      response.end(fs.readFileSync(path.join(staticDir, asset[0])));
    } else if (fixtures[request.url] && !failApi) {
      response.writeHead(200, { ...headers, "Content-Type": "application/json; charset=utf-8" });
      response.end(JSON.stringify(fixtures[request.url]));
    } else {
      response.writeHead(failApi ? 500 : 404, headers);
      response.end('{"error": "secret internal detail"}');
    }
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  baseUrl = `http://127.0.0.1:${server.address().port}`;
});

test.afterAll(async () => {
  if (server) await new Promise((resolve) => server.close(resolve));
});

test.afterEach(() => {
  failApi = false;
});

test("dashboard shows simulation label, plan rows, and twin rows", async ({ page }) => {
  const observed = watchPageErrors(page);
  await page.goto(`${baseUrl}/`);

  await expect(page.getByText("SIMULATION ONLY")).toBeVisible();
  await expect(page.locator("#status")).toHaveText("loaded");
  const planRow = page.locator("#plan-table tbody tr");
  await expect(planRow).toHaveCount(1);
  await expect(planRow).toContainText("image_capture");
  await expect(planRow).toContainText("SIM-SAT-1");
  await expect(planRow.locator("td").nth(4)).toHaveText("none");
  const twinCells = page.locator("#twin-table tbody tr td");
  await expect(twinCells.nth(1)).toHaveText("unknown");
  await expect(twinCells.nth(4)).toHaveText("unknown");
  await expect(twinCells.nth(8)).toHaveText("none");
  expect(observed.errors).toEqual([]);
});

test("dashboard renders untrusted text as text", async ({ page }) => {
  const observed = watchPageErrors(page);
  await page.goto(`${baseUrl}/`);

  await expect(page.locator("#status")).toHaveText("loaded");
  await expect(page.locator("#plan-table tbody td").nth(2)).toHaveText(hostile);
  await expect(page.locator("#twin-table tbody td").first()).toHaveText(hostile);
  await expect(page.locator("img")).toHaveCount(0);
  expect(observed.dialogs).toEqual([]);
  expect(observed.errors).toEqual([]);
});

test("dashboard reports unavailable without raw error text", async ({ page }) => {
  failApi = true;
  await page.goto(`${baseUrl}/`);

  await expect(page.locator("#status")).toHaveText("unavailable");
  await expect(page.locator("body")).not.toContainText("secret internal detail");
});

test("keyboard Tab reaches the table region with visible focus", async ({ page }) => {
  await page.goto(`${baseUrl}/`);
  await expect(page.locator("#status")).toHaveText("loaded");

  await page.keyboard.press("Tab");
  const focused = page.locator(":focus");
  await expect(focused).toHaveAttribute("id", "plan-table");
  const outline = await focused.evaluate((element) => getComputedStyle(element).outlineStyle);
  expect(outline).not.toBe("none");
  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveAttribute("id", "twin-table");
});

test("dashboard has no horizontal page overflow at 320px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto(`${baseUrl}/`);
  await expect(page.locator("#status")).toHaveText("loaded");

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});
