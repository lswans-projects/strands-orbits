"use strict";

const PLAN_COLUMNS = [
  "task_kind",
  "satellite_id",
  "status",
  "version",
  "failure_code",
  "stale_plan",
  "command_id",
  "simulation_id",
];
const TWIN_COLUMNS = [
  "satellite_id",
  "status",
  "version",
  "uncertain",
  "battery_percent",
  "storage_gb",
  "image_count",
  "mode",
  "last_confirmed_command_id",
];
// The server hides these until a command is confirmed; never show a default physical value.
const TWIN_UNKNOWN_FIELDS = new Set(["battery_percent", "storage_gb", "image_count", "mode"]);

function cellText(value, missing) {
  if (value === null || value === undefined) return missing;
  if (typeof value === "boolean") return value ? "true" : "false";
  return String(value);
}

function buildTable(columns, rows, missingFor) {
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const column of columns) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = column;
    headRow.appendChild(th);
  }
  head.appendChild(headRow);
  table.appendChild(head);
  const body = document.createElement("tbody");
  for (const row of rows) {
    const tr = document.createElement("tr");
    for (const column of columns) {
      const td = document.createElement("td");
      td.textContent = cellText(row[column], missingFor(column));
      tr.appendChild(td);
    }
    body.appendChild(tr);
  }
  table.appendChild(body);
  return table;
}

async function getJson(path) {
  const response = await fetch(path, { credentials: "same-origin" });
  if (!response.ok) throw new Error("request failed");
  return response.json();
}

async function load() {
  const status = document.getElementById("status");
  try {
    const [plan, twins] = await Promise.all([getJson("/api/plan"), getJson("/api/twins")]);
    const planRows = Array.isArray(plan && plan.rows) ? plan.rows : [];
    const twinRows = Array.isArray(twins && twins.twins) ? twins.twins : [];
    document
      .getElementById("plan-table")
      .replaceChildren(buildTable(PLAN_COLUMNS, planRows, () => "none"));
    document
      .getElementById("twin-table")
      .replaceChildren(
        buildTable(TWIN_COLUMNS, twinRows, (column) =>
          TWIN_UNKNOWN_FIELDS.has(column) ? "unknown" : "none",
        ),
      );
    status.textContent = "loaded";
  } catch {
    status.textContent = "unavailable";
  }
}

document.addEventListener("DOMContentLoaded", load);
