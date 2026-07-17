import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const root = "/Users/islamhussein/readmydata";
const outputDir = path.join(root, "outputs", "industry-templates");
const staticDir = path.join(root, "static", "templates");
await fs.mkdir(outputDir, { recursive: true });
await fs.mkdir(staticDir, { recursive: true });

const templates = [
  {
    filename: "tour-operator-template.xlsx",
    title: "Tour Operator Bookings",
    mode: "Travel operations",
    headers: ["booking_id", "package", "market", "salesperson", "lead_source", "status", "revenue_usd", "supplier_cost_usd", "net_profit_usd", "pax", "booking_date", "customer", "revenue_type"],
    rows: [
      ["TO-1001", "Nile Discovery", "UK", "Maya", "Referral", "Confirmed", 4200, 2750, 1450, 4, new Date("2026-01-12"), "Sample client A", "One-time"],
      ["TO-1002", "Red Sea Escape", "Germany", "Omar", "Google Ads", "Pending deposit", 3100, 2180, 920, 2, new Date("2026-01-15"), "Sample client B", "One-time"],
    ],
    notes: "Use one row per booking. Upload this sheet in Travel mode. Replace the sample rows and keep the recognized headings.",
  },
  {
    filename: "hotel-operations-template.xlsx",
    title: "Hotel Capacity Operations",
    mode: "Capacity",
    headers: ["inventory_id", "product", "inventory_date", "market", "supplier", "available_units", "committed_units", "sold_units", "released_units", "unit_cost_usd", "unit_revenue_usd", "status"],
    rows: [
      ["HTL-CAI-001", "Cairo City Room", new Date("2026-02-01"), "Cairo", "Sample Hotel", 40, 20, 16, 4, 72, 118, "Open"],
      ["HTL-HRG-001", "Hurghada Resort Room", new Date("2026-02-01"), "Hurghada", "Sample Resort", 30, 24, 21, 3, 95, 155, "Open"],
    ],
    notes: "Use one row per room type and service date. Upload this sheet in Capacity mode to analyze utilization, releases, and contribution.",
  },
  {
    filename: "dmc-supplier-template.xlsx",
    title: "DMC Supplier Control",
    mode: "Suppliers",
    headers: ["supplier_id", "supplier", "category", "market", "booking_id", "service_date", "invoice_date", "due_date", "amount_usd", "paid_amount_usd", "payment_status", "service_failure", "quality_score"],
    rows: [
      ["SUP-001", "Sample Transport Co", "Transport", "Cairo", "TO-1001", new Date("2026-01-14"), new Date("2026-01-15"), new Date("2026-02-14"), 720, 720, "Paid", "No", 4.6],
      ["SUP-002", "Sample Guide Network", "Guiding", "Luxor", "TO-1002", new Date("2026-01-18"), new Date("2026-01-20"), new Date("2026-02-19"), 480, 0, "Open", "No", 4.2],
    ],
    notes: "Use one row per supplier service or invoice. Upload this sheet in Suppliers mode to monitor spend, overdue payments, quality, and failures.",
  },
  {
    filename: "corporate-travel-crm-template.xlsx",
    title: "Corporate Travel CRM",
    mode: "CRM",
    headers: ["lead_id", "customer", "company", "market", "lead_source", "salesperson", "stage", "created_date", "closed_date", "expected_value_usd", "won_value_usd", "lost_reason", "customer_type"],
    rows: [
      ["LEAD-001", "Sample Contact", "Atlas Manufacturing", "Egypt", "Referral", "Nour", "Won", new Date("2026-01-03"), new Date("2026-01-19"), 35000, 33000, "", "Corporate"],
      ["LEAD-002", "Sample Contact 2", "Horizon Advisory", "UAE", "Event", "Karim", "Proposal", new Date("2026-01-11"), null, 22000, 0, "", "Corporate"],
    ],
    notes: "Use one row per sales opportunity. Upload this sheet in CRM mode to analyze conversion, pipeline value, sources, and lost reasons.",
  },
];

for (const spec of templates) {
  const workbook = Workbook.create();
  const data = workbook.worksheets.add("Upload Data");
  const instructions = workbook.worksheets.add("Instructions");
  data.showGridLines = false;
  instructions.showGridLines = false;
  const endColumn = String.fromCharCode(64 + spec.headers.length);
  data.getRange(`A1:${endColumn}1`).values = [spec.headers];
  data.getRange(`A2:${endColumn}${spec.rows.length + 1}`).values = spec.rows;
  data.getRange(`A1:${endColumn}1`).format = {
    fill: "#234746", font: { bold: true, color: "#FFFFFF" },
    wrapText: true, rowHeight: 30,
  };
  data.getRange(`A2:${endColumn}${spec.rows.length + 1}`).format = {
    fill: "#FBFAF7", font: { color: "#18211F" }, rowHeight: 23,
    borders: { insideHorizontal: { style: "thin", color: "#E1D8CA" } },
  };
  data.getUsedRange().format.autofitColumns();
  for (let column = 0; column < spec.headers.length; column += 1) {
    const lengths = spec.rows.map(row => row[column] instanceof Date ? 12 : String(row[column] ?? "").length);
    const width = Math.min(25, Math.max(13, spec.headers[column].length + 2, ...lengths.map(value => value + 2)));
    data.getRangeByIndexes(0, column, spec.rows.length + 1, 1).format.columnWidth = width;
  }
  data.getRange(`A1:${endColumn}${spec.rows.length + 1}`).format.wrapText = true;
  data.getRange(`A2:${endColumn}${spec.rows.length + 1}`).format.rowHeight = 34;
  data.freezePanes.freezeRows(1);
  const table = data.tables.add(`A1:${endColumn}${spec.rows.length + 1}`, true, `Input${spec.filename.replace(/[^a-z]/gi, "")}`);
  table.style = "TableStyleMedium2";
  for (let column = 0; column < spec.headers.length; column += 1) {
    if (spec.headers[column].includes("date")) {
      data.getRangeByIndexes(1, column, spec.rows.length, 1).format.numberFormat = "yyyy-mm-dd";
    }
    if (spec.headers[column].includes("usd") || spec.headers[column].includes("value")) {
      data.getRangeByIndexes(1, column, spec.rows.length, 1).format.numberFormat = '"$"#,##0';
    }
  }

  instructions.getRange("A1:F1").merge();
  instructions.getRange("A1").values = [[spec.title]];
  instructions.getRange("A1:F1").format = {
    fill: "#234746", font: { bold: true, color: "#FFFFFF", size: 20 }, rowHeight: 38,
  };
  instructions.getRange("A3:B7").values = [
    ["Designed for", spec.mode],
    ["How to use", spec.notes],
    ["Step 1", "Delete the two sample rows in Upload Data."],
    ["Step 2", "Paste your own records without changing recognized headings."],
    ["Step 3", `Open Read My Data, choose ${spec.mode}, and upload this workbook.`],
  ];
  instructions.getRange("A3:A7").format = { fill: "#F3EEE5", font: { bold: true, color: "#234746" } };
  instructions.getRange("B3:B7").format = { wrapText: true, font: { color: "#756F66" } };
  instructions.getRange("A3:B7").format.borders = { preset: "outside", style: "thin", color: "#E1D8CA" };
  instructions.getRange("A3:A7").format.columnWidth = 18;
  instructions.getRange("B3:B7").format.columnWidth = 72;
  instructions.getRange("A3:B7").format.rowHeight = 34;

  const errorScan = await workbook.inspect({
    kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A",
    options: { useRegex: true, maxResults: 50 }, summary: `${spec.title} formula error scan`,
  });
  if (errorScan.ndjson.includes("#REF!") || errorScan.ndjson.includes("#DIV/0!")) {
    throw new Error(`Formula error detected in ${spec.filename}`);
  }
  for (const sheetName of ["Upload Data", "Instructions"]) {
    const preview = await workbook.render({ sheetName, autoCrop: "all", scale: 1, format: "png" });
    await fs.writeFile(path.join(outputDir, `${spec.filename}-${sheetName.replaceAll(" ", "-")}.png`), new Uint8Array(await preview.arrayBuffer()));
  }
  const file = await SpreadsheetFile.exportXlsx(workbook);
  await file.save(path.join(outputDir, spec.filename));
  await file.save(path.join(staticDir, spec.filename));
}
