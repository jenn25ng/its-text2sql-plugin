// lib/live-contract.mjs
var PRESETS = { C1_A4: "C1 + A4 \uC870\uAE30 \uC885\uB8CC", E0: "E0 \xB7 \uAE30\uC900\uC120", C2: "C2 \xB7 \uC0AC\uC804+\uC9C0\uD45C+\uACC4\uD68D", C2_status_map: "C2 + \uC2E4\uC81C \uC0C1\uD0DC \uCF54\uB4DC \uB9E4\uD551" };
var LiveError = class extends Error {
  constructor(message, status = 400) {
    super(message);
    this.status = status;
  }
};
function validateInput(body) {
  if (!body || typeof body !== "object" || Array.isArray(body) || Object.keys(body).some((k) => !["question", "conditions", "configs", "request_key"].includes(k))) throw new LiveError("\uC9C8\uBB38\uACFC \uC2E4\uD589 \uAD6C\uC131\uC744 \uD655\uC778\uD574 \uC8FC\uC138\uC694.");
  if (typeof body.question !== "string" || !body.question.trim() || body.question.length > 2e3) throw new LiveError("\uC9C8\uBB38\uC740 1~2000\uC790\uB85C \uC785\uB825\uD574 \uC8FC\uC138\uC694.");
  if (typeof body.conditions !== "string" || body.conditions.length > 6e3) throw new LiveError("\uCD94\uAC00 \uAE30\uC900\uC740 6000\uC790 \uC774\uD558\uB85C \uC785\uB825\uD574 \uC8FC\uC138\uC694.");
  if (!Array.isArray(body.configs) || body.configs.length < 1 || body.configs.length > 3 || new Set(body.configs).size !== body.configs.length || body.configs.some((c) => !Object.hasOwn(PRESETS, c))) throw new LiveError("E0\xB7C2\xB7C2+\uC0C1\uD0DC \uB9E4\uD551 \uC911 1~3\uAC1C\uB97C \uC120\uD0DD\uD574 \uC8FC\uC138\uC694.");
  if (typeof body.request_key !== "string" || !/^[-\w]{8,80}$/.test(body.request_key)) throw new LiveError("\uC2E4\uD589 \uC694\uCCAD \uBC88\uD638\uB97C \uD655\uC778\uD574 \uC8FC\uC138\uC694.");
  return { question: body.question.trim(), conditions: body.conditions.trim(), configs: body.configs, request_key: body.request_key };
}
var LEASE_MS = 12e4;
var ONLINE_MS = 45e3;

// lib/clarification.ts
var clarificationTool = {
  name: "olist_clarify",
  description: "\uB418\uBB3B\uAE30 \uC804\uC5D0 \uD638\uCD9C\uD558\uC138\uC694. \uAC19\uC740 \uBA54\uC2DC\uC9C0 \uC548\uC5D0 \uC758\uBBF8\uAC00 \uB2E4\uB978 \uAD6C\uCCB4\uC801\uC778 \uC120\uD0DD\uC9C0\uC640 \uC120\uD0DD \uC9C8\uBB38\uC744 \uC791\uC131\uD569\uB2C8\uB2E4.",
  annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
  inputSchema: { type: "object", properties: {
    subject: { type: "string", minLength: 1, maxLength: 100 },
    options: { type: "array", minItems: 2, maxItems: 4, uniqueItems: true, items: { type: "string", minLength: 1, maxLength: 150 } }
  }, required: ["subject", "options"], additionalProperties: false }
};
function clarification(args) {
  const { subject, options } = args;
  if (typeof subject !== "string" || !subject.trim() || subject.length > 100 || /[\r\n]/.test(subject) || !Array.isArray(options) || options.length < 2 || options.length > 4 || options.some((x) => typeof x !== "string" || !x.trim() || x.length > 150 || /[\r\n]/.test(x)))
    throw new LiveError("\uD655\uC778\uD560 \uD56D\uBAA9\uACFC \uC11C\uB85C \uB2E4\uB978 \uC120\uD0DD\uC9C0 2~4\uAC1C\uB97C \uC785\uB825\uD558\uC138\uC694.");
  const labels = options.map((x) => x.trim());
  if (new Set(labels.map((x) => x.normalize("NFKC").replace(/\s/g, "").toLowerCase())).size !== labels.length || labels.some((x) => /^(예|아니오|네|아니요|선택지?\s*[1-4AB]|기타)$/.test(x)))
    throw new LiveError("\uC120\uD0DD\uC9C0\uB9C8\uB2E4 \uC801\uC6A9\uD560 \uAC12\uC774\uB098 \uACC4\uC0B0 \uBC29\uBC95\uC744 \uAD6C\uCCB4\uC801\uC73C\uB85C \uC801\uC73C\uC138\uC694.");
  return { question: subject.trim() + " \u2014 \uC5B4\uB290 \uAE30\uC900\uC73C\uB85C \uBCFC\uAE4C\uC694?\n" + labels.map((x, i) => i + 1 + ". " + x).join("\n") };
}

// lib/chat-chart.ts
function chatChart(question, columns, rows, truncated) {
  if (truncated || columns.length !== 2 || rows.length < 2 || rows.length > 36) return;
  const label = rows.every((r) => typeof r[0] === "string") ? 0 : 1;
  const points = rows.map((r) => ({ label: r[label], value: r[1 - label] }));
  if (!points.every((p) => typeof p.label === "string" && p.label.trim() && typeof p.value === "number" && Number.isFinite(p.value) && p.value >= 0)) return;
  if (new Set(points.map((p) => p.label)).size !== points.length) return;
  const values = points.map((p) => Number(p.value)), max = Math.max(...values);
  if (max === 0) return;
  const axis = columns[1 - label];
  if (/추이|월별|매달/.test(question) && points.every((p) => /^\d{4}-(0[1-9]|1[0-2])$/.test(String(p.label)))) {
    const months = points.map((p) => Number(String(p.label).slice(0, 4)) * 12 + Number(String(p.label).slice(5)));
    if (months.some((v, i) => i > 0 && v !== months[i - 1] + 1)) return;
    return { kind: "trend", axis, text: points.map((p) => "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"[Math.round(Number(p.value) / max * 7)]).join(""), first: points[0].label, last: points.at(-1)?.label };
  }
  if (rows.length <= 20 && /상위|큰 순|많은|순위|높은 순/.test(question) && values.every((v, i) => !i || v <= values[i - 1])) {
    return { kind: "bar", axis, text: points.map((p) => String(p.label) + "  " + "\u2588".repeat(Math.round(Number(p.value) / max * 12)) + "  " + p.value).join("\n") };
  }
}

// lib/olist-approved-metrics.json
var olist_approved_metrics_default = [
  {
    name: "customers.customer_count",
    description: "\uACE0\uC720 \uACE0\uAC1D \uC218. \uC870\uD68C \uBC94\uC704\uC5D0\uC11C \uAC19\uC740 \uC0AC\uB78C\uC744 \uD55C \uBA85\uC73C\uB85C \uC13C\uB2E4. \uC5EC\uB7EC \uADF8\uB8F9\uC5D0\uC11C \uAD6C\uB9E4\uD55C \uACE0\uAC1D\uC740 \uAC01 \uADF8\uB8F9\uC5D0 \uD3EC\uD568\uB420 \uC218 \uC788\uB2E4",
    instructions: "",
    sql: "SELECT\n  COUNT(DISTINCT customers.customer_unique_id) AS customer_count\nFROM customers AS customers",
    synonyms: []
  },
  {
    name: "order_items.item_count",
    description: "\uC8FC\uBB38 \uC0C1\uD488 \uC904 \uC218. \uC8FC\uBB38 \uC0C1\uD488 \uD45C \uD55C \uD589\uC744 \uD55C \uAC1C\uB85C \uC13C\uB2E4. \uAC19\uC740 \uC0C1\uD488\uC744 \uC5EC\uB7EC \uAC1C \uC0AC\uBA74 \uD589\uB9C8\uB2E4 \uC13C\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uB294 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uC8FC\uBB38 \uC6D4(orders.order_purchase_timestamp__month)\uBCC4, \uD310\uB9E4\uC790 \uC8FC(sellers.seller_state)\uBCC4, \uC0C1\uD488 \uCE74\uD14C\uACE0\uB9AC\uBCC4\uB85C \uBCF8\uB2E4. \uC8FC\uBB38 \uC0C1\uD488 \uD55C \uD589\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uC8FC\uBB38 \uC218\uB3C4, \uC11C\uB85C \uB2E4\uB978 \uC0C1\uD488 \uC218\uB3C4, \uB4F1\uB85D \uC0C1\uD488 \uC218\uB3C4 \uC544\uB2C8\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uB294 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. \uC9C8\uBB38\uC774 \uC815\uD558\uBA74 orders.order_status \uC870\uAC74\uC744 \uBD99\uC778\uB2E4. \uCE74\uD14C\uACE0\uB9AC\uAC00 \uBE48 \uC0C1\uD488\uC740 products.product_category_name IS NULL, \uC601\uBB38 \uBC88\uC5ED\uC774 \uC5C6\uB294 \uC0C1\uD488\uC740 product_category_name_english IS NULL \uB85C \uACE0\uB978\uB2E4. \uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  COUNT(*) AS item_count\nFROM order_items AS order_items",
    synonyms: []
  },
  {
    name: "order_items.item_freight_total",
    description: "\uC0C1\uD488 \uD56D\uBAA9 \uBC30\uC1A1\uBE44 \uD569\uACC4. \uC8FC\uBB38 \uC0C1\uD488 \uD56D\uBAA9\uC5D0 \uBC30\uBD84\uB41C \uBC30\uC1A1\uBE44\uB97C \uB354\uD55C\uB2E4. \uBAA8\uB4E0 \uC8FC\uBB38 \uC0C1\uD0DC\uB97C \uAE30\uBCF8\uC73C\uB85C \uD3EC\uD568\uD55C\uB2E4",
    instructions: "",
    sql: "SELECT\n  SUM(order_items.freight_value) AS item_freight_total\nFROM order_items AS order_items",
    synonyms: []
  },
  {
    name: "order_items.item_price_total",
    description: "\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4. \uC8FC\uBB38 \uC0C1\uD488 \uD56D\uBAA9\uC758 price \uD569\uACC4\uC774\uBA70 \uBC30\uC1A1\uBE44\uC640 \uACB0\uC81C \uAE08\uC561\uC740 \uBCC4\uB3C4\uB2E4. \uBAA8\uB4E0 \uC8FC\uBB38 \uC0C1\uD0DC\uB97C \uAE30\uBCF8\uC73C\uB85C \uD3EC\uD568\uD55C\uB2E4",
    instructions: "",
    sql: "SELECT\n  SUM(order_items.price) AS item_price_total\nFROM order_items AS order_items",
    synonyms: []
  },
  {
    name: "order_lines.freight",
    description: "\uBC30\uC1A1\uBE44 \uD569\uACC4. canceled\uC640 unavailable \uC8FC\uBB38\uC740 \uBE80\uB2E4",
    instructions: "\uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4. \uB9E4\uCD9C(revenue)\uC5D0\uB294 \uBC30\uC1A1\uBE44\uAC00 \uB4E4\uC5B4 \uC788\uC9C0 \uC54A\uB2E4",
    sql: "SELECT\n  SUM(order_lines.freight_value) FILTER(WHERE\n    NOT order_lines.order_status IN ('canceled', 'unavailable')) AS freight\nFROM (\n  SELECT\n    oi.order_id,\n    oi.order_item_id,\n    oi.shipping_limit_date,\n    oi.price,\n    oi.freight_value,\n    o.order_status,\n    o.order_delivered_carrier_date,\n    c.customer_unique_id,\n    c.customer_state,\n    s.seller_state\n  FROM order_items AS oi\n  LEFT JOIN orders AS o\n    ON o.order_id = oi.order_id\n  LEFT JOIN customers AS c\n    ON c.customer_id = o.customer_id\n  LEFT JOIN sellers AS s\n    ON s.seller_id = oi.seller_id\n) AS order_lines",
    synonyms: []
  },
  {
    name: "order_lines.purchasing_customers",
    description: "\uAD6C\uB9E4 \uACE0\uAC1D \uC218. \uC0C1\uD488\uC744 \uC0B0 \uC2E4\uC81C \uACE0\uAC1D(customer_unique_id)\uC744 \uD55C \uBC88\uC529 \uC13C\uB2E4. canceled\uC640 unavailable \uC8FC\uBB38\uC740 \uBE80\uB2E4",
    instructions: "\uD3C9\uAC00 \uB2F4\uB2F9\uC790\uAC00 \uC9C0\uD45C \uC815\uC758\uB97C \uB123\uC73C\uBA74 \uD3C9\uAC00\uC14B \uC815\uB2F5\uB960\uC774 \uC624\uB974\uB294\uC9C0 \uBCF4\uB824\uACE0 \uC4F4\uB2E4. \uC8FC\uBB38 \uC6D4(orders.order_purchase_timestamp__month)\uBCC4, \uC0C1\uD488 \uCE74\uD14C\uACE0\uB9AC(products.product_category_name)\uBCC4\uB85C \uBCF8\uB2E4. \uACE0\uAC1D\uC740 customers.customer_unique_id \uB85C \uC13C\uB2E4. customer_id \uB294 \uC8FC\uBB38\uB9C8\uB2E4 \uC0C8\uB85C \uBD99\uC5B4 \uC8FC\uBB38 \uC218\uAC00 \uB41C\uB2E4. \uC0C1\uD488\uC774 \uB2F4\uAE34 \uC8FC\uBB38\uC758 \uACE0\uAC1D\uB9CC \uC13C\uB2E4. \uCE74\uD14C\uACE0\uB9AC\uBCC4\uB85C \uBCF4\uBA74 \uADF8 \uCE74\uD14C\uACE0\uB9AC \uC0C1\uD488\uC744 \uC0B0 \uACE0\uAC1D\uC774\uACE0, \uC5EC\uB7EC \uCE74\uD14C\uACE0\uB9AC\uB97C \uC0B0 \uACE0\uAC1D\uC740 \uAC01 \uCE74\uD14C\uACE0\uB9AC\uC5D0 \uD55C \uBC88\uC529 \uB4E4\uC5B4\uAC04\uB2E4. \uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT order_lines.customer_unique_id) FILTER(WHERE\n    NOT order_lines.order_status IN ('canceled', 'unavailable')) AS purchasing_customers\nFROM (\n  SELECT\n    oi.order_id,\n    oi.order_item_id,\n    oi.shipping_limit_date,\n    oi.price,\n    oi.freight_value,\n    o.order_status,\n    o.order_delivered_carrier_date,\n    c.customer_unique_id,\n    c.customer_state,\n    s.seller_state\n  FROM order_items AS oi\n  LEFT JOIN orders AS o\n    ON o.order_id = oi.order_id\n  LEFT JOIN customers AS c\n    ON c.customer_id = o.customer_id\n  LEFT JOIN sellers AS s\n    ON s.seller_id = oi.seller_id\n) AS order_lines",
    synonyms: []
  },
  {
    name: "order_lines.revenue",
    description: "\uC0C1\uD488 \uB9E4\uCD9C\xB7\uC8FC\uBB38\uAE08\uC561. \uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4\uC774\uACE0 \uBC30\uC1A1\uBE44\uB294 \uBE80\uB2E4. canceled\uC640 unavailable \uC8FC\uBB38\uB3C4 \uBE80\uB2E4",
    instructions: "\uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4. \uC77C, \uC8FC, \uC6D4 \uB2E8\uC704\uB85C \uBCFC \uC218 \uC788\uB2E4. \uBC30\uC1A1\uBE44\uAE4C\uC9C0 \uD3EC\uD568\uD55C \uAE08\uC561\uC744 \uBB3C\uC73C\uBA74 freight \uC9C0\uD45C\uB97C \uD568\uAED8 \uACC4\uC0B0\uD574 \uB354\uD558\uACE0, \uADF8\uB807\uAC8C \uB354\uD588\uB2E4\uACE0 \uB2F5\uC5D0 \uBC1D\uD78C\uB2E4",
    sql: "SELECT\n  SUM(order_lines.price) FILTER(WHERE\n    NOT order_lines.order_status IN ('canceled', 'unavailable')) AS revenue\nFROM (\n  SELECT\n    oi.order_id,\n    oi.order_item_id,\n    oi.shipping_limit_date,\n    oi.price,\n    oi.freight_value,\n    o.order_status,\n    o.order_delivered_carrier_date,\n    c.customer_unique_id,\n    c.customer_state,\n    s.seller_state\n  FROM order_items AS oi\n  LEFT JOIN orders AS o\n    ON o.order_id = oi.order_id\n  LEFT JOIN customers AS c\n    ON c.customer_id = o.customer_id\n  LEFT JOIN sellers AS s\n    ON s.seller_id = oi.seller_id\n) AS order_lines",
    synonyms: []
  },
  {
    name: "order_lines.same_state_item_rate",
    description: "\uD310\uB9E4\uC790\xB7\uACE0\uAC1D \uAC19\uC740 \uC8FC \uBE44\uC728(%). \uC8FC\uBB38 \uC0C1\uD488 \uC904 \uC911 \uD310\uB9E4\uC790\uC758 \uC8FC\uC640 \uACE0\uAC1D\uC758 \uC8FC\uAC00 \uAC19\uC740 \uC904\uC758 \uBE44\uC728\uC774\uACE0 0~100 \uB2E8\uC704\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uB294 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uC804\uCCB4 \uAC12\uC73C\uB85C \uBCF4\uAC70\uB098 \uC8FC\uBB38 \uC0C1\uD0DC\xB7\uAE30\uAC04\uC73C\uB85C \uC798\uB77C \uBCF8\uB2E4. \uC8FC\uBB38 \uC0C1\uD488 \uD55C \uC904\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uAC19\uC740 \uC8FC\uB294 sellers.seller_state = customers.customer_state \uB2E4. \uAC12\uC740 0~100 \uB2E8\uC704 \uD37C\uC13C\uD2B8\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uB294 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. \uC9C8\uBB38\uC774 \uBC30\uC1A1 \uC644\uB8CC \uB4F1\uC744 \uC815\uD558\uBA74 orders.order_status \uC870\uAC74\uC744 \uBD99\uC778\uB2E4. \uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  CAST(100.0 * COUNT(*) FILTER(WHERE\n    order_lines.seller_state = order_lines.customer_state) AS REAL) / COUNT(*) AS same_state_item_rate\nFROM (\n  SELECT\n    oi.order_id,\n    oi.order_item_id,\n    oi.shipping_limit_date,\n    oi.price,\n    oi.freight_value,\n    o.order_status,\n    o.order_delivered_carrier_date,\n    c.customer_unique_id,\n    c.customer_state,\n    s.seller_state\n  FROM order_items AS oi\n  LEFT JOIN orders AS o\n    ON o.order_id = oi.order_id\n  LEFT JOIN customers AS c\n    ON c.customer_id = o.customer_id\n  LEFT JOIN sellers AS s\n    ON s.seller_id = oi.seller_id\n) AS order_lines",
    synonyms: []
  },
  {
    name: "order_lines.shipping_limit_on_time_rate",
    description: "\uBC1C\uC1A1 \uAE30\uD55C \uC900\uC218\uC728(%). \uD0DD\uBC30\uC0AC\uC5D0 \uB118\uAE34 \uC8FC\uBB38 \uC0C1\uD488 \uC904 \uC911 \uC778\uACC4 \uB0A0\uC9DC\uAC00 \uBC1C\uC1A1 \uAE30\uD55C \uB0A0\uC9DC \uC774\uC804(\uAC19\uC740 \uB0A0 \uD3EC\uD568)\uC778 \uC904\uC758 \uBE44\uC728\uC774\uACE0 0~100 \uB2E8\uC704\uB2E4",
    instructions: "\uD310\uB9E4\uC790 \uC8FC(sellers.seller_state)\uBCC4\uB85C \uBCF8\uB2E4. \uC8FC\uBB38 \uC0C1\uD488 \uD55C \uC904\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uD0DD\uBC30\uC0AC \uC778\uACC4 \uC2DC\uAC01(order_delivered_carrier_date)\uC774 \uBE48 \uC904\uC740 \uBD84\uC790\xB7\uBD84\uBAA8\uC5D0\uC11C \uBE80\uB2E4. \uC900\uC218\uB294 \uB0A0\uC9DC\uB9CC \uBE44\uAD50\uD574 \uC778\uACC4 \uB0A0\uC9DC \u2264 \uBC1C\uC1A1 \uAE30\uD55C(shipping_limit_date) \uB0A0\uC9DC\uB2E4. \uAC19\uC740 \uB0A0\uC774\uBA74 \uC900\uC218\uB2E4. \uAC12\uC740 0~100 \uB2E8\uC704 \uD37C\uC13C\uD2B8\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uB294 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. \uC9C8\uBB38\uC774 \uBC30\uC1A1 \uC644\uB8CC \uB4F1\uC744 \uC815\uD558\uBA74 orders.order_status \uC870\uAC74\uC744 \uBD99\uC778\uB2E4. \uC0C1\uD488 \uC904\uC774 \uC801\uC740 \uC8FC\uB97C \uBE7C\uB77C\uACE0 \uD558\uBA74 item_count \uC9C0\uD45C\uB97C \uAC19\uC740 \uC870\uAC74\uC73C\uB85C \uD568\uAED8 \uACC4\uC0B0\uD574 \uAC70\uB978\uB2E4. \uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  CAST(100.0 * COUNT(*) FILTER(WHERE\n    CAST(JULIANDAY(DATE(order_lines.shipping_limit_date)) - JULIANDAY(DATE(order_lines.order_delivered_carrier_date)) AS INTEGER) >= 0) AS REAL) / COUNT(*) FILTER(WHERE\n    NOT order_lines.order_delivered_carrier_date IS NULL) AS shipping_limit_on_time_rate\nFROM (\n  SELECT\n    oi.order_id,\n    oi.order_item_id,\n    oi.shipping_limit_date,\n    oi.price,\n    oi.freight_value,\n    o.order_status,\n    o.order_delivered_carrier_date,\n    c.customer_unique_id,\n    c.customer_state,\n    s.seller_state\n  FROM order_items AS oi\n  LEFT JOIN orders AS o\n    ON o.order_id = oi.order_id\n  LEFT JOIN customers AS c\n    ON c.customer_id = o.customer_id\n  LEFT JOIN sellers AS s\n    ON s.seller_id = oi.seller_id\n) AS order_lines",
    synonyms: []
  },
  {
    name: "order_payments.avg_installments",
    description: "\uD3C9\uADE0 \uD560\uBD80 \uD69F\uC218. \uACB0\uC81C \uD589\uB9C8\uB2E4 \uACE0\uAC1D\uC774 \uC120\uD0DD\uD55C \uD560\uBD80 \uD69F\uC218(payment_installments)\uB97C \uD3C9\uADE0 \uB0B8\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uC640 \uAE30\uAC04\uC740 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uACB0\uC81C \uC218\uB2E8(order_payments.payment_type)\uBCC4\uB85C \uBCF8\uB2E4. \uACB0\uC81C \uD55C \uD589\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uC8FC\uBB38 \uB2E8\uC704 \uD3C9\uADE0\uC774 \uC544\uB2C8\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uC640 \uAE30\uAC04\uC740 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. \uC9C8\uBB38\uC774 \uC815\uD558\uBA74 orders.order_status, orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uC870\uAC74\uC744 \uBD99\uC778\uB2E4",
    sql: "SELECT\n  AVG(order_payments.payment_installments) AS avg_installments\nFROM order_payments AS order_payments",
    synonyms: []
  },
  {
    name: "order_payments.payment_amount",
    description: "\uACB0\uC81C \uAE08\uC561. \uACB0\uC81C \uD589\uC758 payment_value \uD569\uACC4\uC774\uACE0 \uBC30\uC1A1\uBE44\uAC00 \uB4E4\uC5B4 \uC788\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uC640 \uAE30\uAC04\uC740 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uACB0\uC81C \uC218\uB2E8(order_payments.payment_type)\uBCC4, \uACE0\uAC1D \uB3C4\uC2DC(customers.customer_city, customers.customer_state \uD568\uAED8)\uBCC4\uB85C \uBCF8\uB2E4. \uD55C \uC8FC\uBB38\uC744 \uC5EC\uB7EC \uC218\uB2E8\uC73C\uB85C \uB098\uB220 \uB0C8\uC73C\uBA74 \uACB0\uC81C \uD55C \uAC74\uC529 \uAC01\uC790\uC758 \uACB0\uC81C \uC218\uB2E8\uC5D0 \uB354\uD55C\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uC640 \uAE30\uAC04\uC740 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. \uC9C8\uBB38\uC774 \uC815\uD558\uBA74 orders.order_status, orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uC870\uAC74\uC744 \uBD99\uC778\uB2E4. \uC0C1\uD488\xB7\uCE74\uD14C\uACE0\uB9AC\xB7\uD310\uB9E4\uC790 \uAE30\uC900\uC73C\uB85C\uB294 \uBB36\uC9C0 \uC54A\uB294\uB2E4. \uACB0\uC81C \uD589\uC774 \uC0C1\uD488 \uC218\uB9CC\uD07C \uBD88\uC5B4\uB09C\uB2E4. \uB9E4\uCD9C(revenue, \uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4)\uACFC \uB2E4\uB978 \uAC12\uC774\uB2E4",
    sql: "SELECT\n  SUM(order_payments.payment_value) AS payment_amount\nFROM order_payments AS order_payments",
    synonyms: []
  },
  {
    name: "order_payments.payment_count",
    description: "\uACB0\uC81C \uAC74\uC218. \uACB0\uC81C \uD589 \uC218\uC774\uACE0, \uD55C \uC8FC\uBB38\uC744 \uC5EC\uB7EC \uBC88 \uB098\uB220 \uB0B4\uBA74 \uACB0\uC81C\uB9C8\uB2E4 \uD55C \uAC74\uC73C\uB85C \uC13C\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uC640 \uAE30\uAC04\uC740 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uACB0\uC81C \uC218\uB2E8(order_payments.payment_type)\uBCC4\uB85C \uBCF8\uB2E4. \uACB0\uC81C \uD55C \uD589\uC774 \uD55C \uAC74\uC774\uB2E4. \uC8FC\uBB38 \uC218\uAC00 \uC544\uB2C8\uB2E4(\uC8FC\uBB38 \uD558\uB098\uC5D0 \uACB0\uC81C\uAC00 \uC5EC\uB7EC \uD589\uC77C \uC218 \uC788\uB2E4). \uC8FC\uBB38 \uC0C1\uD0DC\uC640 \uAE30\uAC04\uC740 \uAE30\uBCF8\uC73C\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. \uC9C8\uBB38\uC774 \uC815\uD558\uBA74 orders.order_status, orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uC870\uAC74\uC744 \uBD99\uC778\uB2E4",
    sql: "SELECT\n  COUNT(*) AS payment_count\nFROM order_payments AS order_payments",
    synonyms: []
  },
  {
    name: "order_reviews.average_review_score",
    description: "\uB9AC\uBDF0 \uD589 \uD3C9\uADE0 \uC810\uC218. \uC870\uD68C \uBC94\uC704\uC5D0\uC11C \uB9AC\uBDF0 \uD55C \uD589\uC5D0 \uAC19\uC740 \uAC00\uC911\uCE58\uB97C \uC900\uB2E4. \uBAA8\uB4E0 \uC8FC\uBB38 \uC0C1\uD0DC\uB97C \uAE30\uBCF8\uC73C\uB85C \uD3EC\uD568\uD55C\uB2E4",
    instructions: "\uC8FC\uBB38\uBCC4 \uB300\uD45C \uB9AC\uBDF0\uAC00 \uD544\uC694\uD55C \uC9D1\uACC4\uC5D0\uB294 \uB300\uD45C \uD589\uC744 \uACE0\uB978 \uB4A4 \uD3C9\uADE0\uC744 \uACC4\uC0B0\uD55C\uB2E4",
    sql: "SELECT\n  AVG(order_reviews.review_score) AS average_review_score\nFROM order_reviews AS order_reviews",
    synonyms: []
  },
  {
    name: "order_reviews.avg_review_answer_days",
    description: "\uB9CC\uC871\uB3C4 \uC870\uC0AC \uD3C9\uADE0 \uC751\uB2F5 \uC77C\uC218. \uC870\uC0AC\uB97C \uBCF4\uB0B8 \uB0A0\uBD80\uD130 \uACE0\uAC1D\uC758 \uC751\uB2F5 \uC2DC\uAC01\uAE4C\uC9C0 \uAC78\uB9B0 \uC2DC\uAC04\uC744 \uC77C \uB2E8\uC704(\uC18C\uC218 \uD3EC\uD568)\uB85C \uD3C9\uADE0 \uB0B8\uB2E4",
    instructions: "\uB9AC\uBDF0 \uC810\uC218(review_score)\uBCC4\uB85C \uBCF8\uB2E4. \uB2F5\uBCC0 \uC77C\uC218\uB294 review_answer_timestamp \u2212 review_creation_date \uB97C \uC2DC\xB7\uBD84\xB7\uCD08\uAE4C\uC9C0 \uBC18\uC601\uD55C \uC77C \uB2E8\uC704 \uC2E4\uC218\uB2E4. \uB9AC\uBDF0 \uD55C \uD589\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uAE30\uAC04\uACFC \uC8FC\uBB38 \uC0C1\uD0DC\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4. review_answer_timestamp\uB294 \uACE0\uAC1D\uC758 \uC751\uB2F5 \uC2DC\uAC01\uC774\uB2E4. \uD310\uB9E4\uC790\uAC00 \uB9AC\uBDF0\uC5D0 \uB2F5\uD55C \uC2DC\uAC01\uC740 \uC774 \uB370\uC774\uD130\uC5D0 \uC5C6\uB2E4",
    sql: "SELECT\n  AVG(\n    CAST(CAST((JULIANDAY(order_reviews.review_answer_timestamp) - JULIANDAY(order_reviews.review_creation_date)) * 86400.0 AS INTEGER) AS REAL) / 86400.0\n  ) AS avg_review_answer_days\nFROM order_reviews AS order_reviews",
    synonyms: []
  },
  {
    name: "order_reviews.complaint_review_rate",
    description: "\uBD88\uB9CC \uB9AC\uBDF0 \uBE44\uC728(%). 1~5\uC810 \uB9AC\uBDF0 \uC911 1~2\uC810 \uB9AC\uBDF0\uC758 \uBE44\uC728\uC774\uACE0 0~100 \uB2E8\uC704\uB2E4",
    instructions: "\uB9AC\uBDF0 \uC0DD\uC131\uC77C(review_creation_date__day)\uBCC4\uB85C \uBCF8\uB2E4. \uBD88\uB9CC \uB9AC\uBDF0\uB294 review_score \uAC00 1 \uB610\uB294 2 \uC778 \uB9AC\uBDF0\uB2E4. \uB9AC\uBDF0 \uAE00 \uB0B4\uC6A9\uC740 \uBCF4\uC9C0 \uC54A\uB294\uB2E4. \uBD84\uBAA8\uB294 \uC810\uC218\uAC00 1~5 \uC778 \uB9AC\uBDF0 \uD589 \uC218, \uBD84\uC790\uB294 \uADF8\uC911 1~2\uC810 \uB9AC\uBDF0 \uD589 \uC218\uB2E4. \uACE0\uAC1D \uC218\uB098 \uC8FC\uBB38 \uC218\uB97C \uC138\uC9C0 \uC54A\uB294\uB2E4. \uAC12\uC740 0~100 \uB2E8\uC704 \uD37C\uC13C\uD2B8\uB2E4. \uB450 \uB0A0\uC9DC\uC758 \uC99D\uAC10\uC740 \uD37C\uC13C\uD2B8\uD3EC\uC778\uD2B8(pp)\uB85C \uBE7C\uC11C \uB0B8\uB2E4. \uB0A0\uC9DC\uB294 review_creation_date(\uB9AC\uBDF0 \uC0DD\uC131\uC77C)\uB85C \uC790\uB978\uB2E4. \uB9AC\uBDF0 \uC751\uB2F5 \uC2DC\uAC01\uC774 \uC544\uB2C8\uB2E4. \uADF8\uB0A0 \uB9AC\uBDF0\uAC00 \uC5C6\uC73C\uBA74 \uAC12\uC740 NULL \uC774\uB2E4. \uD558\uB8E8 \uB9AC\uBDF0 \uC218\uAC00 1\uAC74\uC5D0\uC11C \uC218\uBC31 \uAC74\uAE4C\uC9C0\uB77C \uB9AC\uBDF0\uAC00 \uC801\uC740 \uB0A0\uC740 \uAC12\uC774 \uD06C\uAC8C \uD754\uB4E4\uB9B0\uB2E4",
    sql: "SELECT\n  AVG(\n    CASE\n      WHEN order_reviews.review_score IN (1, 2)\n      THEN 100.0\n      WHEN order_reviews.review_score IN (3, 4, 5)\n      THEN 0.0\n    END\n  ) AS complaint_review_rate\nFROM order_reviews AS order_reviews",
    synonyms: []
  },
  {
    name: "order_reviews.review_count",
    description: "\uB9AC\uBDF0 \uC218. \uB9AC\uBDF0 \uD45C \uD55C \uD589\uC744 \uD55C \uAC1C\uB85C \uC13C\uB2E4. \uAE30\uAC04\uACFC \uC8FC\uBB38 \uC0C1\uD0DC\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uB9AC\uBDF0 \uC810\uC218(review_score)\uBCC4\uB85C \uBCF8\uB2E4. \uB9AC\uBDF0 \uD55C \uD589\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uD55C \uC8FC\uBB38\uC5D0 \uB9AC\uBDF0\uAC00 \uC5EC\uB7EC \uAC1C\uBA74 \uBAA8\uB450 \uC13C\uB2E4. \uB9AC\uBDF0\uAC00 \uB2EC\uB9B0 \uC8FC\uBB38 \uC218\uAC00 \uC544\uB2C8\uB2E4. \uAE30\uAC04\uC744 \uBB3C\uC73C\uBA74 review_creation_date(\uB9AC\uBDF0 \uC0DD\uC131\uC77C)\uB85C \uC790\uB978\uB2E4. \uC8FC\uBB38\uC77C\xB7\uC8FC\uBB38 \uC0C1\uD0DC\uB85C \uAC70\uB974\uB77C\uACE0 \uD558\uBA74 orders.order_purchase_timestamp, orders.order_status \uC870\uAC74\uC744 \uBD99\uC778\uB2E4",
    sql: "SELECT\n  COUNT(*) AS review_count\nFROM order_reviews AS order_reviews",
    synonyms: []
  },
  {
    name: "orders.all_order_count",
    description: "\uC804\uCCB4 \uC8FC\uBB38 \uC218. \uC9C8\uBB38\uC5D0\uC11C \uC9C0\uC815\uD55C \uBC94\uC704\uC758 \uACE0\uC720 \uC8FC\uBB38 \uC218\uC774\uBA70 \uBAA8\uB4E0 \uC0C1\uD0DC\uB97C \uAE30\uBCF8\uC73C\uB85C \uD3EC\uD568\uD55C\uB2E4",
    instructions: "\uC8FC\uBB38 \uC0C1\uD0DC(order_status)\uBCC4, \uC8FC\uBB38 \uC6D4\uBCC4\uB85C \uBCF8\uB2E4. \uC8FC\uBB38 \uD55C \uAC74\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uC8FC\uBB38 \uC0C1\uD0DC\uB85C \uAC70\uB974\uC9C0 \uC54A\uB294\uB2E4(canceled\uC640 unavailable \uD3EC\uD568). \uC9C8\uBB38\uC774 \uC0C1\uD0DC\uB97C \uC815\uD558\uBA74 order_status \uC870\uAC74\uC744 \uBD99\uC778\uB2E4. \uAE30\uAC04\uC740 order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4. order_count\uB294 canceled\uC640 unavailable\uC744 \uBE80 \uC8FC\uBB38 \uC218\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT orders.order_id) AS all_order_count\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.avg_delivery_days_exact",
    description: "\uD3C9\uADE0 \uBC30\uC1A1 \uC77C\uC218. \uBC30\uC1A1 \uC644\uB8CC \uC8FC\uBB38\uC758 \uAD6C\uB9E4 \uC2DC\uAC01\uBD80\uD130 \uACE0\uAC1D \uB3C4\uCC29 \uC2DC\uAC01\uAE4C\uC9C0 \uAC78\uB9B0 \uC2DC\uAC04\uC744 \uC77C \uB2E8\uC704(\uC18C\uC218 \uD3EC\uD568)\uB85C \uD3C9\uADE0 \uB0B8\uB2E4",
    instructions: "\uACE0\uAC1D \uC8FC(customers.customer_state)\uBCC4\uB85C \uBCF8\uB2E4. \uBC30\uC1A1 \uC644\uB8CC(delivered) \uC8FC\uBB38\uB9CC \uB123\uACE0, \uB3C4\uCC29 \uC2DC\uAC01\uC774 \uBE48 \uC8FC\uBB38\uC740 \uBE80\uB2E4. \uBC30\uC1A1 \uC77C\uC218\uB294 \uB3C4\uCC29 \uC2DC\uAC01 \u2212 \uAD6C\uB9E4 \uC2DC\uAC01\uC744 \uC2DC\xB7\uBD84\xB7\uCD08\uAE4C\uC9C0 \uBC18\uC601\uD55C \uC77C \uB2E8\uC704 \uC2E4\uC218\uB2E4. \uB2EC\uB825 \uB0A0\uC9DC\uB07C\uB9AC \uBE80 \uC815\uC218 \uC77C\uC218\uAC00 \uC544\uB2C8\uB2E4. \uAE30\uAC04\uC740 order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4. avg_delivery_days \uC9C0\uD45C\uB294 \uB2EC\uB825 \uB0A0\uC9DC \uCC28\uC774\uB77C \uAC12\uC774 \uB2E4\uB974\uB2E4",
    sql: "SELECT\n  AVG(\n    CAST(CAST((JULIANDAY(orders.order_delivered_customer_date) - JULIANDAY(orders.order_purchase_timestamp)) * 86400.0 AS INTEGER) AS REAL) / 86400.0\n  ) FILTER(WHERE\n    orders.order_status = 'delivered') AS avg_delivery_days_exact\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.delivery_judged_order_count",
    description: "\uC9C0\uC5F0 \uD310\uC815 \uB300\uC0C1 \uC8FC\uBB38 \uC218. \uBC30\uC1A1 \uC644\uB8CC \uC8FC\uBB38 \uC911 \uC2E4\uC81C \uB3C4\uCC29\uC77C\uACFC \uC608\uC0C1 \uB3C4\uCC29\uC77C\uC774 \uBAA8\uB450 \uC788\uB294 \uC8FC\uBB38\uC744 \uC13C\uB2E4",
    instructions: "\uC8FC\uBB38 \uC5F0\uB3C4\xB7\uAE30\uAC04\uC73C\uB85C \uC798\uB77C \uBCF8\uB2E4. \uBC30\uC1A1 \uC644\uB8CC(delivered)\uC774\uBA74\uC11C \uC2E4\uC81C \uB3C4\uCC29\uC77C\uACFC \uC608\uC0C1 \uB3C4\uCC29\uC77C\uC774 \uBAA8\uB450 \uC788\uB294 \uC8FC\uBB38\uC744 \uD55C \uBC88\uC529 \uC13C\uB2E4. \uBC30\uC1A1 \uC9C0\uC5F0 \uBE44\uC728(late_delivery_rate)\uC758 \uBD84\uBAA8\uB2E4. \uAE30\uAC04\uC740 order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT orders.order_id) FILTER(WHERE\n    orders.order_status = 'delivered'\n    AND NOT orders.order_delivered_customer_date IS NULL\n    AND NOT orders.order_estimated_delivery_date IS NULL) AS delivery_judged_order_count\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.failed_order_count",
    description: "\uC2E4\uD328 \uC8FC\uBB38 \uC218. \uCDE8\uC18C(canceled) \uB610\uB294 \uD310\uB9E4 \uBD88\uAC00(unavailable) \uC0C1\uD0DC\uC778 \uACE0\uC720 \uC8FC\uBB38 \uC218",
    instructions: "",
    sql: "SELECT\n  COUNT(DISTINCT orders.order_id) FILTER(WHERE\n    orders.order_status IN ('canceled', 'unavailable')) AS failed_order_count\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.failed_order_rate",
    description: "\uC8FC\uBB38 \uC2E4\uD328\uC728(%). \uC870\uD68C \uBC94\uC704\uC758 \uACE0\uC720 \uC8FC\uBB38 \uC911 canceled \uB610\uB294 unavailable \uC8FC\uBB38\uC758 \uBE44\uC728. \uB300\uC0C1\uC774 \uC5C6\uC73C\uBA74 NULL",
    instructions: "",
    sql: "SELECT\n  CAST(100.0 * COUNT(DISTINCT orders.order_id) FILTER(WHERE\n    orders.order_status IN ('canceled', 'unavailable')) AS REAL) / NULLIF(COUNT(DISTINCT orders.order_id), 0) AS failed_order_rate\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.late_delivery_rate",
    description: "\uBC30\uC1A1 \uC9C0\uC5F0 \uBE44\uC728(%). \uBC30\uC1A1 \uC644\uB8CC \uC8FC\uBB38 \uC911 \uC2E4\uC81C \uB3C4\uCC29 \uB0A0\uC9DC\uAC00 \uC608\uC0C1 \uB3C4\uCC29 \uB0A0\uC9DC\uBCF4\uB2E4 \uB4A4\uC778 \uC8FC\uBB38\uC758 \uBE44\uC728\uC774\uACE0 0~100 \uB2E8\uC704\uB2E4",
    instructions: "\uC8FC\uBB38 \uC5F0\uB3C4\xB7\uAE30\uAC04\uC73C\uB85C \uC798\uB77C \uBCF8\uB2E4. \uB300\uC0C1(\uBD84\uBAA8)\uC740 \uBC30\uC1A1 \uC644\uB8CC(delivered)\uC774\uBA74\uC11C \uC2E4\uC81C \uB3C4\uCC29\uC77C\uACFC \uC608\uC0C1 \uB3C4\uCC29\uC77C\uC774 \uBAA8\uB450 \uC788\uB294 \uC8FC\uBB38\uC774\uB2E4. \uB3C4\uCC29\uC77C\uC774 \uBE48 \uC8FC\uBB38\uC740 \uD310\uB2E8\uD560 \uC218 \uC5C6\uC5B4 \uBE80\uB2E4. \uC9C0\uC5F0\uC740 \uB0A0\uC9DC\uB9CC \uBE44\uAD50\uD574 \uC2E4\uC81C \uB3C4\uCC29 \uB0A0\uC9DC\uAC00 \uC608\uC0C1 \uB3C4\uCC29 \uB0A0\uC9DC\uBCF4\uB2E4 \uB4A4\uC778 \uACBD\uC6B0\uB2E4. \uC608\uC0C1\uC77C \uB2F9\uC77C \uB3C4\uCC29\uC740 \uC9C0\uC5F0\uC774 \uC544\uB2C8\uB2E4. \uC608\uC0C1 \uB3C4\uCC29\uC77C\uC740 \uBAA8\uB450 0\uC2DC\uB77C \uC2DC\uAC01\uAE4C\uC9C0 \uBE44\uAD50\uD558\uBA74 \uB2F9\uC77C \uB3C4\uCC29\uC774 \uC9C0\uC5F0\uC73C\uB85C \uC798\uBABB \uC7A1\uD78C\uB2E4. \uAC12\uC740 0~100 \uB2E8\uC704 \uD37C\uC13C\uD2B8\uB2E4. \uAE30\uAC04\uC740 order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  AVG(\n    CASE\n      WHEN CAST(JULIANDAY(DATE(orders.order_delivered_customer_date)) - JULIANDAY(DATE(orders.order_estimated_delivery_date)) AS INTEGER) > 0\n      THEN 100.0\n      ELSE 0.0\n    END\n  ) FILTER(WHERE\n    orders.order_status = 'delivered'\n    AND NOT orders.order_delivered_customer_date IS NULL\n    AND NOT orders.order_estimated_delivery_date IS NULL) AS late_delivery_rate\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.late_order_count",
    description: "\uC9C0\uC5F0 \uC8FC\uBB38 \uC218. \uBC30\uC1A1 \uC644\uB8CC \uC8FC\uBB38 \uC911 \uC2E4\uC81C \uB3C4\uCC29 \uB0A0\uC9DC\uAC00 \uC608\uC0C1 \uB3C4\uCC29 \uB0A0\uC9DC\uBCF4\uB2E4 \uB4A4\uC778 \uC8FC\uBB38\uC744 \uC13C\uB2E4",
    instructions: "\uC8FC\uBB38 \uC5F0\uB3C4\xB7\uAE30\uAC04\uC73C\uB85C \uC798\uB77C \uBCF8\uB2E4. \uBC30\uC1A1 \uC644\uB8CC(delivered)\uC774\uBA74\uC11C \uC2E4\uC81C \uB3C4\uCC29\uC77C\uACFC \uC608\uC0C1 \uB3C4\uCC29\uC77C\uC774 \uBAA8\uB450 \uC788\uB294 \uC8FC\uBB38 \uC911, \uB0A0\uC9DC\uB9CC \uBE44\uAD50\uD574 \uC2E4\uC81C \uB3C4\uCC29 \uB0A0\uC9DC\uAC00 \uC608\uC0C1 \uB0A0\uC9DC\uBCF4\uB2E4 \uB4A4\uC778 \uC8FC\uBB38\uC744 \uC13C\uB2E4. \uC608\uC0C1\uC77C \uB2F9\uC77C \uB3C4\uCC29\uC740 \uC9C0\uC5F0\uC774 \uC544\uB2C8\uB2E4. \uC608\uC0C1 \uB3C4\uCC29\uC77C\uC740 \uBAA8\uB450 0\uC2DC\uB77C \uC2DC\uAC01\uAE4C\uC9C0 \uBE44\uAD50\uD558\uBA74 \uB2F9\uC77C \uB3C4\uCC29\uC774 \uC9C0\uC5F0\uC73C\uB85C \uC798\uBABB \uC7A1\uD78C\uB2E4. \uBC30\uC1A1 \uC9C0\uC5F0 \uBE44\uC728(late_delivery_rate)\uC758 \uBD84\uC790\uB2E4. \uAE30\uAC04\uC740 order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT orders.order_id) FILTER(WHERE\n    orders.order_status = 'delivered'\n    AND NOT orders.order_delivered_customer_date IS NULL\n    AND NOT orders.order_estimated_delivery_date IS NULL\n    AND CAST(JULIANDAY(DATE(orders.order_delivered_customer_date)) - JULIANDAY(DATE(orders.order_estimated_delivery_date)) AS INTEGER) > 0) AS late_order_count\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "orders.order_count",
    description: "\uC720\uD6A8 \uC8FC\uBB38 \uC218. canceled\uC640 unavailable\uC744 \uC81C\uC678\uD55C \uACE0\uC720 \uC8FC\uBB38 \uC218",
    instructions: "\uAE30\uAC04\uC740 order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4. \uC77C, \uC8FC, \uC6D4 \uB2E8\uC704\uB85C \uBCFC \uC218 \uC788\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT orders.order_id) FILTER(WHERE\n    NOT orders.order_status IN ('canceled', 'unavailable')) AS order_count\nFROM orders AS orders",
    synonyms: []
  },
  {
    name: "products.product_count",
    description: "\uB4F1\uB85D \uC0C1\uD488 \uC218. \uC0C1\uD488 \uD45C\uC5D0 \uB4F1\uB85D\uB41C \uC0C1\uD488\uC744 \uD558\uB098\uC529 \uC13C\uB2E4. \uD310\uB9E4 \uC5EC\uBD80\uB294 \uB530\uC9C0\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uCE74\uD14C\uACE0\uB9AC \uC601\uBB38\uBA85(product_category_name_translation.product_category_name_english)\uBCC4\uB85C \uBCF8\uB2E4. \uC0C1\uD488 \uD55C \uAC1C(product_id)\uB97C \uD55C \uBC88 \uC13C\uB2E4. \uC8FC\uBB38 \uC0C1\uD488 \uC904 \uC218\uAC00 \uC544\uB2C8\uB2E4. \uC8FC\uBB38 \uAE30\uAC04\xB7\uC0C1\uD0DC \uC870\uAC74\uC744 \uBD99\uC774\uBA74 \uB4F1\uB85D \uC0C1\uD488 \uC804\uCCB4\uAC00 \uC544\uB2C8\uB77C \uADF8 \uC870\uAC74\uC758 \uC8FC\uBB38\uC5D0 \uB2F4\uAE34 \uC0C1\uD488\uB9CC \uC13C\uB2E4. \uCE74\uD14C\uACE0\uB9AC\uAC00 \uBE44\uC5C8\uAC70\uB098 \uC601\uBB38 \uBC88\uC5ED\uC774 \uC5C6\uB294 \uC0C1\uD488\uC740 \uC601\uBB38\uBA85\uC774 NULL \uB85C \uBB36\uC778\uB2E4. \uC9C8\uBB38\uC774 \uBE7C\uB77C\uACE0 \uD558\uBA74 product_category_name_english IS NOT NULL \uC870\uAC74\uC744 \uBD99\uC778\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT products.product_id) AS product_count\nFROM products AS products",
    synonyms: []
  },
  {
    name: "review_lines.avg_review_score",
    description: "\uBC30\uC1A1 \uC644\uB8CC \uC8FC\uBB38\uC758 \uD3C9\uADE0 \uB9AC\uBDF0 \uC810\uC218. \uBC30\uC1A1 \uC644\uB8CC \uC8FC\uBB38\uC5D0 \uB2EC\uB9B0 \uB9AC\uBDF0 \uD589\uC758 \uC810\uC218(1~5)\uB97C \uD3C9\uADE0 \uB0B8\uB2E4",
    instructions: "\uCE74\uD14C\uACE0\uB9AC \uB2F4\uB2F9\uC790\uAC00 \uD488\uC9C8 \uAC1C\uC120\uC774 \uD544\uC694\uD55C \uACF3\uC744 \uACE0\uB974\uB824\uACE0 \uACE0\uAC1D \uC8FC(customers.customer_state)\uBCC4\uB85C \uBCF8\uB2E4. \uAE30\uAC04\uC740 orders.order_purchase_timestamp(\uC8FC\uBB38\uC77C) \uAE30\uC900\uC73C\uB85C \uC790\uB978\uB2E4. \uCE74\uD14C\uACE0\uB9AC\uBCC4 \uC9D1\uACC4\uB294 \uC8FC\uBB38\uACFC \uCE74\uD14C\uACE0\uB9AC \uC870\uD569\uC744 \uD55C \uD589\uC73C\uB85C \uB9CC\uB4E0 \uB4A4 \uB9AC\uBDF0 \uD589\uC744 \uC5F0\uACB0\uD574\uC57C \uD55C\uB2E4. \uACE0\uAC1D\uC774 \uC801\uC740 \uC8FC\uB294 \uB9AC\uBDF0 \uBA87 \uAC74\uC5D0 \uD3C9\uADE0\uC774 \uD06C\uAC8C \uD754\uB4E4\uB9B0\uB2E4(\uC608: RR \uACE0\uAC1D 46\uBA85)",
    sql: "SELECT\n  AVG(review_lines.review_score) FILTER(WHERE\n    review_lines.order_status = 'delivered') AS avg_review_score\nFROM (\n  SELECT\n    r.review_id,\n    r.order_id,\n    r.review_score,\n    o.order_status\n  FROM order_reviews AS r\n  LEFT JOIN orders AS o\n    ON o.order_id = r.order_id\n) AS review_lines",
    synonyms: []
  },
  {
    name: "sellers.seller_count",
    description: "\uD310\uB9E4\uC790 \uC218. \uD310\uB9E4\uC790 \uD45C\uC5D0 \uB4F1\uB85D\uB41C \uD310\uB9E4\uC790\uB97C \uD55C \uBA85\uC529 \uC13C\uB2E4. \uD310\uB9E4 \uC2E4\uC801\uC740 \uB530\uC9C0\uC9C0 \uC54A\uB294\uB2E4",
    instructions: "\uD310\uB9E4\uC790 \uC8FC(seller_state)\uBCC4\uB85C \uBCF8\uB2E4. \uD310\uB9E4\uC790 \uD55C \uBA85(seller_id)\uC744 \uD55C \uBC88 \uC13C\uB2E4. \uC8FC\uBB38 \uAE30\uAC04\xB7\uC0C1\uD0DC \uC870\uAC74\uC744 \uBD99\uC774\uBA74 \uB4F1\uB85D \uD310\uB9E4\uC790 \uC804\uCCB4\uAC00 \uC544\uB2C8\uB77C \uADF8 \uC870\uAC74\uC758 \uC8FC\uBB38\uC5D0 \uC0C1\uD488\uC774 \uB2F4\uAE34 \uD310\uB9E4\uC790\uB9CC \uC13C\uB2E4",
    sql: "SELECT\n  COUNT(DISTINCT sellers.seller_id) AS seller_count\nFROM sellers AS sellers",
    synonyms: []
  }
];

// lib/approved-metrics.ts
var normalize = (s) => s.normalize("NFKC").toLowerCase().replace(/\(%\)|[\s·]/g, "");
var aliases = {
  "orders.late_delivery_rate": ["\uBC30\uC1A1 \uC9C0\uC5F0\uC728", "\uBC30\uC1A1 \uC9C0\uC5F0\uB960"],
  "orders.failed_order_rate": ["\uC2E4\uD328 \uC8FC\uBB38 \uBE44\uC728", "\uC8FC\uBB38 \uC2E4\uD328 \uBE44\uC728"],
  "order_reviews.complaint_review_rate": ["\uACE0\uAC1D \uBD88\uB9CC \uB9AC\uBDF0 \uBE44\uC728", "\uBD88\uB9CC \uB9AC\uBDF0\uC728"]
};
function lookupApproved(term) {
  const key = normalize(term);
  return olist_approved_metrics_default.filter((m) => {
    const label = m.description.split(".")[0];
    return [m.name, label, ...label.split("\xB7"), ...m.synonyms, ...aliases[m.name] ?? []].some((v) => normalize(v) === key);
  }).map((m) => ({ name: m.name, formula: m.sql, meaning: [m.description, m.instructions].filter(Boolean).join("\n") }));
}

// lib/metric-resolution.ts
var compact = (s) => s.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
var aliases2 = {
  \uB9E4\uCD9C: ["\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4", "\uACB0\uC81C \uAE08\uC561 \uD569\uACC4"],
  \uB9E4\uCD9C\uC561: ["\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4", "\uACB0\uC81C \uAE08\uC561 \uD569\uACC4"],
  \uCD1D\uB9E4\uCD9C: ["\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4", "\uACB0\uC81C \uAE08\uC561 \uD569\uACC4"],
  \uCD1D\uB9E4\uCD9C\uC561: ["\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4", "\uACB0\uC81C \uAE08\uC561 \uD569\uACC4"],
  \uC0C1\uD488\uB9E4\uCD9C: ["\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4"],
  \uC0C1\uD488\uB9E4\uCD9C\uC561: ["\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4"],
  \uACB0\uC81C\uC561: ["\uACB0\uC81C \uAE08\uC561 \uD569\uACC4"],
  \uCD1D\uACB0\uC81C\uC561: ["\uACB0\uC81C \uAE08\uC561 \uD569\uACC4"],
  \uC8FC\uBB38\uC218\uC8FC\uBB38\uAC74\uC218: ["\uC8FC\uBB38 \uC218"],
  \uC8FC\uBB38\uAC74\uC218: ["\uC8FC\uBB38 \uC218"],
  \uACE0\uC720\uACE0\uAC1D\uC218: ["\uACE0\uAC1D \uC218"],
  \uACE0\uAC1D\uC218: ["\uACE0\uAC1D \uC218"],
  \uB9AC\uBDF0\uAC74\uC218: ["\uB9AC\uBDF0 \uC218"]
};
function resolveMetric(query, fixed, approved) {
  const raw = query.trim();
  const term = compact(/[가-힣]/.test(raw) ? raw.replace(/(?:\s+[a-zA-Z_][a-zA-Z_0-9]*)+$/, "") : raw);
  const names = new Set(aliases2[term] ?? []);
  let matches = fixed.filter((m) => !term || compact(m.name) === term);
  if (!matches.length) matches = fixed.filter((m) => names.has(m.name));
  const source = matches.length ? "fixed" : "approved";
  if (source === "approved") matches = approved(term);
  return {
    source,
    matches,
    ambiguous: !!term && matches.length > 1,
    next: !term ? "\uC870\uD68C\uD560 \uC9C0\uD45C \uC774\uB984\uC744 \uC9C0\uC815\uD558\uC138\uC694." : matches.length === 1 ? "\uC774 \uACC4\uC0B0 \uAE30\uC900\uC744 \uC0AC\uC6A9\uD558\uC138\uC694." : matches.length ? "\uC9C8\uBB38\uC5D0 \uBA85\uC2DC\uB41C \uC0B0\uC2DD\uC744 \uC801\uC6A9\uD558\uC138\uC694. \uAD6C\uBD84\uD560 \uC218 \uC5C6\uC744 \uB54C\uB9CC \uC120\uD0DD\uC744 \uC694\uCCAD\uD558\uC138\uC694." : "\uC9C8\uBB38\uC774\uB098 \uC55E\uC120 \uB2F5\uC5D0 \uACC4\uC0B0 \uAE30\uC900\uC774 \uC788\uC73C\uBA74 \uADF8\uB300\uB85C \uC870\uD68C\uD558\uC138\uC694. \uBE60\uC9C4 \uAE30\uC900\uB9CC \uBB3C\uC5B4\uBCF4\uC138\uC694."
  };
}

// lib/olist-catalog.json
var olist_catalog_default = {
  tables: {
    orders: [
      {
        name: "order_id",
        description: "\uC8FC\uBB38\uC744 \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "customer_id",
        description: "\uC8FC\uBB38\uBCC4\uB85C \uC0DD\uC131\uB418\uB294 \uACE0\uAC1D\uBC88\uD638. \uAC19\uC740 \uACE0\uAC1D\uC774\uC5B4\uB3C4 \uC8FC\uBB38\uC5D0 \uB530\uB77C \uB2EC\uB77C\uC9C8 \uC218 \uC788\uB2E4."
      },
      {
        name: "order_status",
        description: "\uC8FC\uBB38\uC758 \uCC98\uB9AC \uC0C1\uD0DC\uB97C \uB098\uD0C0\uB0B4\uB294 \uAC12\uC774\uB2E4. \uC0C1\uD0DC\uBCC4 \uC815\uD655\uD55C \uBC1C\uC0DD \uC870\uAC74\uACFC \uC0C1\uD0DC \uC804\uD658 \uC21C\uC11C\uB294 \uD655\uC778\uB418\uC9C0 \uC54A\uC558\uB2E4."
      },
      {
        name: "order_purchase_timestamp",
        description: "\uAD6C\uB9E4\uAC00 \uAE30\uB85D\uB41C \uC2DC\uAC01. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12\uC740 `YYYY-MM-DD HH:MM:SS` \uD615\uC2DD\uC774\uB2E4."
      },
      {
        name: "order_approved_at",
        description: "\uACB0\uC81C\uAC00 \uC2B9\uC778\uB41C \uC2DC\uAC01. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12\uC740 `YYYY-MM-DD HH:MM:SS` \uD615\uC2DD\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "order_delivered_carrier_date",
        description: "\uC8FC\uBB38 \uC0C1\uD488\uC774 \uBB3C\uB958\uC0AC\uB85C \uC804\uB2EC\uB41C \uC2DC\uAC01. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12\uC740 `YYYY-MM-DD HH:MM:SS` \uD615\uC2DD\uC774\uB2E4. \uAC12\uC774 \uBE44\uC5B4 \uC788\uC744 \uC218 \uC788\uB2E4."
      },
      {
        name: "order_delivered_customer_date",
        description: "\uC0C1\uD488\uC774 \uACE0\uAC1D\uC5D0\uAC8C \uBC30\uC1A1\uB41C \uC2DC\uAC01. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12\uC740 `YYYY-MM-DD HH:MM:SS` \uD615\uC2DD\uC774\uB2E4. \uAC12\uC774 \uBE44\uC5B4 \uC788\uC744 \uC218 \uC788\uB2E4."
      },
      {
        name: "order_estimated_delivery_date",
        description: "\uACE0\uAC1D\uC5D0\uAC8C \uC548\uB0B4\uB41C \uC608\uC0C1 \uBC30\uC1A1\uC77C. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12\uC740 `YYYY-MM-DD HH:MM:SS` \uD615\uC2DD\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uC2DC\uAC04 \uBD80\uBD84\uC740 \uBAA8\uB450 `00:00:00`\uC774\uBA70, \uC774\uB97C \uC2E4\uC81C \uC790\uC815 \uBC30\uC1A1 \uC608\uC815 \uC2DC\uAC01\uC73C\uB85C \uD574\uC11D\uD558\uC9C0 \uC54A\uB294\uB2E4."
      }
    ],
    customers: [
      {
        name: "customer_id",
        description: "\uC8FC\uBB38\uBCC4\uB85C \uC0DD\uC131\uB418\uB294 \uACE0\uAC1D\uBC88\uD638. \uAC19\uC740 \uACE0\uAC1D\uC774\uC5B4\uB3C4 \uC8FC\uBB38\uC5D0 \uB530\uB77C \uB2EC\uB77C\uC9C8 \uC218 \uC788\uB2E4."
      },
      {
        name: "customer_unique_id",
        description: "\uACE0\uAC1D \uACE0\uC720 \uBC88\uD638. \uAC19\uC740 \uACE0\uAC1D\uC740 \uC5B4\uB5A4 \uC8FC\uBB38\uC744 \uD558\uB354\uB77C\uB3C4 \uB3D9\uC77C\uD55C \uBC88\uD638\uB85C \uC2DD\uBCC4\uB41C\uB2E4."
      },
      {
        name: "customer_zip_code_prefix",
        description: "\uACE0\uAC1D \uC6B0\uD3B8\uBC88\uD638 \uC55E\uC790\uB9AC."
      },
      {
        name: "customer_city",
        description: "\uACE0\uAC1D \uC8FC\uC18C\uC5D0 \uAE30\uB85D\uB41C \uB3C4\uC2DC \uC774\uB984."
      },
      {
        name: "customer_state",
        description: "\uACE0\uAC1D \uC8FC\uC18C\uC5D0 \uAE30\uB85D\uB41C \uBE0C\uB77C\uC9C8 \uC8FC \uCF54\uB4DC."
      }
    ],
    order_items: [
      {
        name: "order_id",
        description: "\uC8FC\uBB38\uC744 \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "order_item_id",
        description: "\uC8FC\uBB38 \uB0B4 \uC0C1\uD488 \uD56D\uBAA9\uC744 \uAD6C\uBD84\uD558\uB294 \uC21C\uBC88. \uC8FC\uBB38\uB9C8\uB2E4 \uAC19\uC740 \uC21C\uBC88\uC774 \uBC18\uBCF5\uB420 \uC218 \uC788\uB2E4."
      },
      {
        name: "product_id",
        description: "\uC0C1\uD488 \uC790\uCCB4\uB97C \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "seller_id",
        description: "\uC0C1\uD488\uC744 \uD310\uB9E4\uD55C \uD310\uB9E4\uC790\uB97C \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "shipping_limit_date",
        description: "\uD310\uB9E4\uC790\uAC00 \uC0C1\uD488\uC744 \uBB3C\uB958 \uD30C\uD2B8\uB108\uC5D0\uAC8C \uC804\uB2EC\uD574\uC57C \uD558\uB294 \uAE30\uD55C. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12\uC740 `YYYY-MM-DD HH:MM:SS` \uD615\uC2DD\uC774\uB2E4."
      },
      {
        name: "price",
        description: "\uC8FC\uBB38\uC5D0 \uD3EC\uD568\uB41C \uC0C1\uD488 \uD56D\uBAA9\uC758 \uAC00\uACA9. \uC8FC\uBB38 \uC804\uCCB4 \uAC00\uACA9\uC744 \uB73B\uD558\uC9C0 \uC54A\uB294\uB2E4."
      },
      {
        name: "freight_value",
        description: "\uC0C1\uD488 \uD56D\uBAA9\uC5D0 \uBC30\uBD84\uB41C \uBC30\uC1A1\uBE44."
      }
    ],
    order_payments: [
      {
        name: "order_id",
        description: "\uC8FC\uBB38\uC744 \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "payment_sequential",
        description: "\uC8FC\uBB38 \uB0B4 \uACB0\uC81C \uD56D\uBAA9\uC744 \uAD6C\uBD84\uD558\uB294 \uC21C\uBC88. \uC8FC\uBB38\uB9C8\uB2E4 \uAC19\uC740 \uC21C\uBC88\uC774 \uBC18\uBCF5\uB420 \uC218 \uC788\uB2E4."
      },
      {
        name: "payment_type",
        description: "\uD574\uB2F9 \uACB0\uC81C \uD56D\uBAA9\uC5D0\uC11C \uC120\uD0DD\uD55C \uACB0\uC81C \uC218\uB2E8."
      },
      {
        name: "payment_installments",
        description: "\uD574\uB2F9 \uACB0\uC81C \uD56D\uBAA9\uC5D0\uC11C \uC120\uD0DD\uD55C \uD560\uBD80 \uD69F\uC218."
      },
      {
        name: "payment_value",
        description: "\uD574\uB2F9 \uACB0\uC81C \uD56D\uBAA9\uC758 \uAE08\uC561. \uC8FC\uBB38 \uC804\uCCB4\uC758 \uACB0\uC81C \uAE08\uC561\uACFC \uB2E4\uB97C \uC218 \uC788\uB2E4."
      }
    ],
    order_reviews: [
      {
        name: "review_id",
        description: "\uB9AC\uBDF0\uB97C \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638. \uACF5\uD1B5 DB\uC5D0\uC11C\uB294 \uAC19\uC740 \uBC88\uD638\uAC00 \uC11C\uB85C \uB2E4\uB978 \uC8FC\uBB38\uC5D0 \uBC18\uBCF5\uB418\uBA70, \uBC18\uBCF5 \uC774\uC720\uB294 \uD655\uC778\uB418\uC9C0 \uC54A\uC558\uB2E4."
      },
      {
        name: "order_id",
        description: "\uC8FC\uBB38\uC744 \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "review_score",
        description: "\uB9CC\uC871\uB3C4 \uC124\uBB38\uC5D0\uC11C \uBD80\uC5EC\uD55C \uC810\uC218. \uCC99\uB3C4\uB294 1~5\uC810\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C\uB294 \uAC19\uC740 \uB9AC\uBDF0 \uBC88\uD638\uC5D0 \uC11C\uB85C \uB2E4\uB978 \uC810\uC218\uAC00 \uAE30\uB85D\uB41C \uC0AC\uB840\uAC00 \uC5C6\uB2E4."
      },
      {
        name: "review_comment_title",
        description: "\uACE0\uAC1D\uC774 \uB9AC\uBDF0\uC5D0 \uB0A8\uAE34 \uC81C\uBAA9. \uD3EC\uB974\uD22C\uAC08\uC5B4\uB85C \uC791\uC131\uB41C\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "review_comment_message",
        description: "\uACE0\uAC1D\uC774 \uB9AC\uBDF0\uC5D0 \uB0A8\uAE34 \uBCF8\uBB38. \uD3EC\uB974\uD22C\uAC08\uC5B4\uB85C \uC791\uC131\uB41C\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "review_creation_date",
        description: "\uACE0\uAC1D\uC5D0\uAC8C \uB9CC\uC871\uB3C4 \uC124\uBB38\uC774 \uBC1C\uC1A1\uB41C \uB0A0\uC9DC\xB7\uC2DC\uAC01. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12 \uD615\uC2DD\uC740 `YYYY-MM-DD HH:MM:SS`\uC774\uB2E4. \uC2DC\uAC04 \uBD80\uBD84\uC774 `00:00:00`\uC774\uC5B4\uB3C4 \uC2E4\uC81C \uBC1C\uC1A1 \uC2DC\uAC01\uC774 \uC790\uC815\uC774\uB77C\uB294 \uB73B\uC778\uC9C0\uB294 \uD655\uC778\uB418\uC9C0 \uC54A\uC558\uB2E4."
      },
      {
        name: "review_answer_timestamp",
        description: "\uACE0\uAC1D\uC774 \uB9CC\uC871\uB3C4 \uC124\uBB38\uC5D0 \uC751\uB2F5\uD55C \uC2DC\uAC01. SQLite \uC800\uC7A5\uD615\uC740 `TEXT`\uC774\uBA70, \uAC12 \uD615\uC2DD\uC740 `YYYY-MM-DD HH:MM:SS`\uC774\uB2E4."
      }
    ],
    products: [
      {
        name: "product_id",
        description: "\uC0C1\uD488 \uC790\uCCB4\uB97C \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "product_category_name",
        description: "\uD3EC\uB974\uD22C\uAC08\uC5B4 \uC0C1\uD488 \uCE74\uD14C\uACE0\uB9AC\uBA85. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "product_name_lenght",
        description: "\uC0C1\uD488\uBA85\uC758 \uBB38\uC790 \uC218. \uACF5\uBC31 \uD3EC\uD568 \uC5EC\uBD80\uB294 \uD655\uC778\uB418\uC9C0 \uC54A\uC558\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "product_description_lenght",
        description: "\uC0C1\uD488 \uC124\uBA85\uC758 \uBB38\uC790 \uC218. \uACF5\uBC31 \uD3EC\uD568 \uC5EC\uBD80\uB294 \uD655\uC778\uB418\uC9C0 \uC54A\uC558\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "product_photos_qty",
        description: "\uC0C1\uD488\uC5D0 \uAC8C\uC2DC\uB41C \uC0AC\uC9C4 \uAC1C\uC218. \uAC12\uC774 \uBE44\uC5B4 \uC788\uC744 \uC218 \uC788\uC73C\uBA70, \uBE48 \uAC12\uC774 \uC0AC\uC9C4 0\uAC1C\uB97C \uB73B\uD558\uB294\uC9C0\uB294 \uD655\uC778\uB418\uC9C0 \uC54A\uC558\uB2E4."
      },
      {
        name: "product_weight_g",
        description: "\uC0C1\uD488 \uBB34\uAC8C. \uB2E8\uC704\uB294 \uADF8\uB7A8(g)\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "product_length_cm",
        description: "\uC0C1\uD488 \uAE38\uC774. \uB2E8\uC704\uB294 \uC13C\uD2F0\uBBF8\uD130(cm)\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "product_height_cm",
        description: "\uC0C1\uD488 \uB192\uC774. \uB2E8\uC704\uB294 \uC13C\uD2F0\uBBF8\uD130(cm)\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      },
      {
        name: "product_width_cm",
        description: "\uC0C1\uD488 \uB108\uBE44. \uB2E8\uC704\uB294 \uC13C\uD2F0\uBBF8\uD130(cm)\uC774\uB2E4. \uACF5\uD1B5 DB\uC5D0\uC11C \uAC12\uC774 \uC5C6\uB294 \uD589\uC740 NULL\uB85C \uC800\uC7A5\uB41C\uB2E4."
      }
    ],
    sellers: [
      {
        name: "seller_id",
        description: "\uD310\uB9E4\uC790\uB97C \uC2DD\uBCC4\uD558\uB294 \uBC88\uD638."
      },
      {
        name: "seller_zip_code_prefix",
        description: "\uD310\uB9E4\uC790 \uC6B0\uD3B8\uBC88\uD638\uC758 \uC55E 5\uC790\uB9AC. \uACF5\uD1B5 DB\uC5D0\uC11C\uB294 `INTEGER`\uB85C \uC800\uC7A5\uB418\uC5B4 \uC55E\uC790\uB9AC 0\uC774 \uBCF4\uC874\uB418\uC9C0 \uC54A\uC744 \uC218 \uC788\uB2E4. 5\uC790\uB9AC\uB85C \uD45C\uC2DC\uD560 \uB54C\uB294 \uD544\uC694\uD55C \uACBD\uC6B0 \uC67C\uCABD\uC5D0 0\uC744 \uBD99\uC778\uB2E4."
      },
      {
        name: "seller_city",
        description: "\uD310\uB9E4\uC790\uAC00 \uC704\uCE58\uD55C \uB3C4\uC2DC \uC774\uB984."
      },
      {
        name: "seller_state",
        description: "\uD310\uB9E4\uC790\uAC00 \uC704\uCE58\uD55C \uBE0C\uB77C\uC9C8\uC758 \uC8FC."
      }
    ],
    product_category_name_translation: [
      {
        name: "product_category_name",
        description: "\uD3EC\uB974\uD22C\uAC08\uC5B4 \uC0C1\uD488 \uCE74\uD14C\uACE0\uB9AC\uBA85."
      },
      {
        name: "product_category_name_english",
        description: "\uC0C1\uD488 \uCE74\uD14C\uACE0\uB9AC\uC758 \uC601\uC5B4 \uBC88\uC5ED\uBA85."
      }
    ]
  },
  metrics: [
    {
      name: "\uC8FC\uBB38 \uC218",
      formula: "COUNT(DISTINCT orders.order_id)",
      meaning: "\uC8FC\uBB38 ID \uD558\uB098\uB97C \uC8FC\uBB38 \uD55C \uAC74\uC73C\uB85C \uC13C\uB2E4."
    },
    {
      name: "\uACE0\uAC1D \uC218",
      formula: "COUNT(DISTINCT customers.customer_unique_id)",
      meaning: "customer_unique_id \uD558\uB098\uB97C \uC0AC\uB78C \uD55C \uBA85\uC73C\uB85C \uC13C\uB2E4. customer_id\uB294 \uC8FC\uBB38\uBCC4 \uACE0\uAC1D \uB808\uCF54\uB4DC \uC2DD\uBCC4\uC790\uB2E4."
    },
    {
      name: "\uC0C1\uD488 \uC218",
      formula: "COUNT(DISTINCT products.product_id)",
      meaning: "\uC11C\uB85C \uB2E4\uB978 \uC0C1\uD488 ID \uC218\uB2E4."
    },
    {
      name: "\uD310\uB9E4\uC790 \uC218",
      formula: "COUNT(DISTINCT sellers.seller_id)",
      meaning: "\uC11C\uB85C \uB2E4\uB978 \uD310\uB9E4\uC790 ID \uC218\uB2E4."
    },
    {
      name: "\uC0C1\uD488 \uD56D\uBAA9 \uC218",
      formula: "COUNT(*) on order_items",
      meaning: "\uC8FC\uBB38 \uC548\uC758 \uC0C1\uD488 \uD589 \uC218\uB2E4. \uC218\uB7C9 \uCEEC\uB7FC\uC740 \uC5C6\uC73C\uBBC0\uB85C \uC2E4\uC81C \uB0B1\uAC1C \uC218\uC640 \uAC19\uB2E4\uACE0 \uAC00\uC815\uD558\uC9C0 \uC54A\uB294\uB2E4."
    },
    {
      name: "\uACB0\uC81C \uD56D\uBAA9 \uC218",
      formula: "COUNT(*) on order_payments",
      meaning: "\uACB0\uC81C \uD14C\uC774\uBE14\uC758 \uD589 \uC218\uB2E4. \uC8FC\uBB38 \uC218\uC640 \uB2E4\uB97C \uC218 \uC788\uB2E4."
    },
    {
      name: "\uB9AC\uBDF0 \uC218",
      formula: "COUNT(*) on order_reviews",
      meaning: "\uB9AC\uBDF0 \uD14C\uC774\uBE14\uC758 \uD589 \uC218\uB2E4. \uB9AC\uBDF0 ID\uC758 \uACE0\uC720 \uAC1C\uC218\uC640 \uAC19\uB2E4\uACE0 \uAC00\uC815\uD558\uC9C0 \uC54A\uB294\uB2E4."
    },
    {
      name: "\uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4",
      formula: "SUM(order_items.price)",
      meaning: "\uC0C1\uD488 \uD56D\uBAA9 \uD589\uC758 price \uD569\uACC4\uB2E4. \uBC30\uC1A1\uBE44\uC640 \uACB0\uC81C \uAE08\uC561\uC740 \uD3EC\uD568\uD558\uC9C0 \uC54A\uB294\uB2E4."
    },
    {
      name: "\uBC30\uC1A1\uBE44 \uD569\uACC4",
      formula: "SUM(order_items.freight_value)",
      meaning: "\uC0C1\uD488 \uD56D\uBAA9 \uD589\uC758 \uBC30\uC1A1\uBE44 \uD569\uACC4\uB2E4."
    },
    {
      name: "\uACB0\uC81C \uAE08\uC561 \uD569\uACC4",
      formula: "SUM(order_payments.payment_value)",
      meaning: "\uACB0\uC81C \uD56D\uBAA9 \uD589\uC758 \uACB0\uC81C \uAE08\uC561 \uD569\uACC4\uB2E4. \uC0C1\uD488 \uAC00\uACA9 \uD569\uACC4\uC640 \uBCC4\uB3C4 \uC9C0\uD45C\uB2E4."
    },
    {
      name: "\uD3C9\uADE0 \uB9AC\uBDF0 \uC810\uC218",
      formula: "AVG(order_reviews.review_score)",
      meaning: "\uB9AC\uBDF0 \uD14C\uC774\uBE14\uC758 \uB9AC\uBDF0 \uD589 \uB2E8\uC704 \uD3C9\uADE0\uC774\uB2E4. \uC8FC\uBB38 \uB2E8\uC704 \uB300\uD45C \uC810\uC218\uB098 \uC8FC\uBB38\uBCC4 \uD3C9\uADE0\uC744 \uB73B\uD558\uC9C0 \uC54A\uB294\uB2E4."
    }
  ],
  status: "# orders.order_status \uCF54\uB4DC\uC640 \uC758\uBBF8\n\n| \uC800\uC7A5 \uCF54\uB4DC | \uC758\uBBF8 |\n| --- | --- |\n| delivered | \uBC30\uC1A1 \uC644\uB8CC |\n| canceled | \uCDE8\uC18C |\n| unavailable | \uD310\uB9E4 \uBD88\uAC00(\uC0C1\uD488 \uC5C6\uC74C) |\n",
  sources: {
    "evals/combined/schema.snapshot.json": "17d976bf4feddf9b4ca4a4332bcb113436a0c8a0a16910df667da39b741bd929",
    "experiments/inputs/B1-corrected/column-descriptions.md": "997d16882085494b47ef3abd09c708219c8ec7b40a6029091abf2292d55c5730",
    "experiments/inputs/B3/metrics.md": "d56b60d61ff6088eed745909801d7707d24fa4e3e19275f24afec0df23402b4b",
    "experiments/inputs/status-codes/order-status.md": "d6621fd2477796f5be228b119a449457ae5cf1cca2c42e3326c8b726029a7645"
  }
};

// lib/olist-catalog-tools.ts
var descriptions = {
  olist_list_datasets: "\uC870\uD68C \uAC00\uB2A5\uD55C \uBD84\uC11D \uB370\uC774\uD130\uC640 \uD14C\uC774\uBE14 \uBAA9\uB85D\uC744 \uD655\uC778\uD569\uB2C8\uB2E4.",
  olist_describe_table: "\uD14C\uC774\uBE14\uC758 \uC2E4\uC81C \uCEEC\uB7FC\uACFC \uC2A4\uD130\uB514 \uCEEC\uB7FC \uC0AC\uC804\uC758 \uC758\uBBF8\uB97C \uC870\uD68C\uD569\uB2C8\uB2E4. orders\uC5D0\uB294 \uD655\uC778\uB41C \uC0C1\uD0DC \uCF54\uB4DC\uB3C4 \uD3EC\uD568\uD569\uB2C8\uB2E4.",
  olist_find_metrics: "\uC9C8\uBB38\uC5D0 \uB098\uC628 \uC9C0\uD45C \uC774\uB984 \uD558\uB098\uB9CC \uC785\uB825\uD558\uC138\uC694(\uC608: \uD310\uB9E4\uC790 \uC218). \uC601\uC5B4 \uBC88\uC5ED\uC774\uB098 \uC720\uC758\uC5B4\uB97C \uB367\uBD99\uC774\uC9C0 \uB9C8\uC138\uC694. \uACE0\uC815 \uC0AC\uC804\uC744 \uC6B0\uC120\uD558\uACE0 \uBBF8\uB4F1\uB85D \uC6A9\uC5B4\uB9CC \uB85C\uCEEC \uC2B9\uC778 \uC9C0\uD45C\uC5D0\uC11C \uCC3E\uC2B5\uB2C8\uB2E4. \uAC80\uC0C9\uC5B4\uB97C \uC0DD\uB7B5\uD558\uBA74 \uC804\uCCB4 \uC0AC\uC804\uC744 \uBC18\uD658\uD569\uB2C8\uB2E4. \uB9E4\uCD9C \uAE30\uC900\uC774 \uC774\uBBF8 \uBA85\uC2DC\uB410\uC73C\uBA74 \uADF8\uB300\uB85C \uC801\uC6A9\uD558\uC138\uC694.",
  olist_draft_metric: "\uC0AC\uC6A9\uC790\uC640 \uC815\uD55C \uC9C0\uD45C \uC774\uB984\uACFC \uC815\uC758\uB97C \uC774\uBC88 \uBD84\uC11D \uC870\uAC74\uC73C\uB85C \uC815\uB9AC\uD569\uB2C8\uB2E4. \uC0AC\uC6A9\uC790\uAC00 \uB3D9\uC758\uD55C \uB4A4 conditions\uB97C olist_ask\uC5D0 \uC804\uB2EC\uD558\uC138\uC694. \uD300 \uC0AC\uC804\uC5D0 \uC800\uC7A5\uD558\uC9C0 \uC54A\uC2B5\uB2C8\uB2E4."
};
var fields = { olist_list_datasets: [], olist_describe_table: ["table"], olist_find_metrics: ["query"], olist_draft_metric: ["name", "definition"] };
var catalogTools = Object.entries(descriptions).map(([name, description]) => {
  const keys = fields[name];
  return { name, description, annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false }, inputSchema: { type: "object", properties: Object.fromEntries(keys.map((k) => [k, { type: "string", minLength: 1, maxLength: k === "definition" ? 1500 : 120 }])), required: name === "olist_find_metrics" ? [] : keys, additionalProperties: false } };
});
function hasCatalogTool(name) {
  return typeof name === "string" && Object.hasOwn(fields, name);
}
function catalogAnswer(name, args) {
  const allowed = fields[name];
  if (!args || typeof args !== "object" || Array.isArray(args) || Object.keys(args).some((k) => !allowed.includes(k))) throw new LiveError("\uC785\uB825 \uD56D\uBAA9\uC744 \uD655\uC778\uD558\uC138\uC694.");
  const param = (k, max = 120) => {
    const v = args[k];
    if (typeof v !== "string" || !v.trim() || v.length > max) throw new LiveError(k + " \uAC12\uC744 \uD655\uC778\uD558\uC138\uC694.");
    return v.trim();
  };
  if (name === "olist_list_datasets") return { datasets: [{ id: "olist", name: "Olist \uACF5\uAC1C \uC774\uCEE4\uBA38\uC2A4", tables: Object.keys(olist_catalog_default.tables) }] };
  if (name === "olist_describe_table") {
    const table = param("table");
    if (!Object.hasOwn(olist_catalog_default.tables, table)) throw new LiveError("\uB4F1\uB85D\uB41C \uD14C\uC774\uBE14 \uC774\uB984\uC744 \uD655\uC778\uD558\uC138\uC694.");
    return { table, columns: olist_catalog_default.tables[table], status_codes: table === "orders" ? olist_catalog_default.status : void 0 };
  }
  if (name === "olist_draft_metric") return { scope: "\uC774\uBC88 \uBD84\uC11D", conditions: param("name") + "\uC758 \uC815\uC758: " + param("definition", 1500), requires_user_confirmation: true };
  const query = args.query === void 0 ? "" : param("query");
  return resolveMetric(query, olist_catalog_default.metrics, lookupApproved);
}

// lib/live-queue.mjs
var stmt = (db, sql, ...args) => db.prepare(sql).bind(...args);
async function expire(db, now) {
  await stmt(db, "UPDATE live_jobs SET status='error',finished_at=?,result=? WHERE status='running' AND lease_until<?", now, JSON.stringify({ error: "\uC2E4\uD589\uAE30 \uC5F0\uACB0\uC774 \uB04A\uACBC\uC2B5\uB2C8\uB2E4. \uC790\uB3D9 \uC7AC\uC2E4\uD589\uD558\uC9C0 \uC54A\uC558\uC2B5\uB2C8\uB2E4." }), now).run();
  await stmt(db, "UPDATE live_jobs SET status='error',finished_at=?,result=? WHERE status='queued' AND created_at<?", now, JSON.stringify({ error: "\uB300\uAE30 \uC2DC\uAC04\uC774 \uC9C0\uB098 \uC2E4\uD589\uD558\uC9C0 \uC54A\uC558\uC2B5\uB2C8\uB2E4." }), now - 18e5).run();
}
async function workerState(db, now) {
  const w = await stmt(db, "SELECT seen_at,info FROM live_workers WHERE id=?", "mac").first();
  return { online: !!w && now - w.seen_at < ONLINE_MS, last_seen: w?.seen_at ?? null, info: w ? JSON.parse(w.info) : null };
}
async function submit(db, userId, body, now, id) {
  const p = validateInput(body);
  await expire(db, now);
  const existing = await stmt(db, "SELECT id FROM live_jobs WHERE user_id=? AND request_key=?", userId, p.request_key).first();
  if (existing) return existing;
  if (!(await workerState(db, now)).online) throw new LiveError("\uB9E5 \uC2E4\uD589\uAE30\uAC00 \uC5F0\uACB0\uB418\uC9C0 \uC54A\uC558\uC2B5\uB2C8\uB2E4. \uC2E4\uD589\uAE30\uAC00 \uC628\uB77C\uC778\uC774 \uB41C \uB4A4 \uB2E4\uC2DC \uC2DC\uB3C4\uD574 \uC8FC\uC138\uC694.", 503);
  const inserted = await stmt(db, `INSERT INTO live_jobs (id,user_id,request_key,payload,status,created_at)
 SELECT ?,?,?,?,'queued',? WHERE
 (SELECT COUNT(*) FROM live_jobs WHERE user_id=? AND created_at>?)<5 AND
 (SELECT COUNT(*) FROM live_jobs WHERE user_id=? AND status IN ('queued','running'))<2 AND
 (SELECT COUNT(*) FROM live_jobs WHERE status IN ('queued','running'))<12
 ON CONFLICT(user_id,request_key) DO NOTHING RETURNING id`, id, userId, p.request_key, JSON.stringify(p), now, userId, now - 36e5, userId).first();
  if (inserted) return inserted;
  const duplicate = await stmt(db, "SELECT id FROM live_jobs WHERE user_id=? AND request_key=?", userId, p.request_key).first();
  if (duplicate) return duplicate;
  throw new LiveError("\uB300\uAE30 \uC694\uCCAD\uC774 \uB9CE\uAC70\uB098 \uC2DC\uAC04\uB2F9 5\uD68C \uC81C\uD55C\uC5D0 \uB3C4\uB2EC\uD588\uC2B5\uB2C8\uB2E4. \uC7A0\uC2DC \uB4A4 \uB2E4\uC2DC \uC2DC\uB3C4\uD574 \uC8FC\uC138\uC694.", 429);
}
async function readJob(db, userId, id, now) {
  await expire(db, now);
  const row = await stmt(db, "SELECT id,status,created_at,started_at,finished_at,result,payload FROM live_jobs WHERE id=? AND user_id=?", id, userId).first();
  if (!row) throw new LiveError("\uC774 \uACC4\uC815\uC758 \uC2E4\uD589 \uAE30\uB85D\uC744 \uCC3E\uC9C0 \uBABB\uD588\uC2B5\uB2C8\uB2E4.", 404);
  return { ...row, request: JSON.parse(row.payload), payload: void 0, result: row.result ? JSON.parse(row.result) : null };
}
async function heartbeat(db, now, info, jobId, token) {
  await expire(db, now);
  await stmt(db, "INSERT INTO live_workers (id,seen_at,info) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET seen_at=excluded.seen_at,info=excluded.info", "mac", now, JSON.stringify(info)).run();
  if (jobId && token) await stmt(db, "UPDATE live_jobs SET lease_until=? WHERE id=? AND claim_token=? AND status='running'", now + LEASE_MS, jobId, token).run();
  return { ok: true };
}
async function claim(db, now, token) {
  await expire(db, now);
  return stmt(db, `UPDATE live_jobs SET status='running',started_at=?,lease_until=?,claim_token=?
 WHERE id=(SELECT id FROM live_jobs WHERE status='queued' ORDER BY created_at,id LIMIT 1)
 AND NOT EXISTS(SELECT 1 FROM live_jobs WHERE status='running') RETURNING id,payload,claim_token`, now, now + LEASE_MS, token).first();
}
async function complete(db, now, id, token, result) {
  if (!result || typeof result !== "object" || Array.isArray(result)) throw new LiveError("\uC2E4\uD589 \uACB0\uACFC \uD615\uC2DD \uC624\uB958");
  const data = JSON.stringify(result);
  if (data.length > 45e4) throw new LiveError("\uC2E4\uD589 \uACB0\uACFC\uAC00 \uC800\uC7A5 \uD55C\uB3C4\uB97C \uB118\uC5C8\uC2B5\uB2C8\uB2E4.");
  const row = await stmt(db, "UPDATE live_jobs SET status='done',finished_at=?,result=? WHERE id=? AND claim_token=? AND status='running' AND lease_until>=? RETURNING id", now, data, id, token, now).first();
  if (!row) {
    const existing = await stmt(db, "SELECT status,result FROM live_jobs WHERE id=? AND claim_token=?", id, token).first();
    if (existing?.status === "done" && existing.result === data) return { ok: true };
    throw new LiveError("\uC885\uB8CC\uB410\uAC70\uB098 \uB2E4\uB978 \uC2E4\uD589\uC774 \uB9E1\uC740 \uC694\uCCAD\uC785\uB2C8\uB2E4.", 409);
  }
  return { ok: true };
}

// lib/study-mcp.ts
var tools = [
  ...catalogTools,
  clarificationTool,
  { name: "olist_ask", description: "Olist \uACF5\uAC1C \uC774\uCEE4\uBA38\uC2A4 \uB370\uC774\uD130\uB97C \uC870\uD68C\uD569\uB2C8\uB2E4. \uACC4\uC0B0 \uAE30\uC900\uACFC \uC6D0\uD558\uB294 \uCD9C\uB825 \uC5F4\uC774 \uBAA8\uD638\uD558\uBA74 \uCD5C\uB300 \uB450 \uBC88 \uD655\uC778\uD558\uACE0 conditions\uC5D0 \uD569\uC758 \uB0B4\uC6A9\uC744 \uB2F4\uC73C\uC138\uC694. C1 \uC0AC\uC804\uACFC A4 \uC870\uAE30 \uC885\uB8CC\uB85C SQL\uC744 \uC0DD\uC131\uD569\uB2C8\uB2E4. \uBC18\uD658\uB41C id\uB85C olist_result\uB97C \uD638\uCD9C\uD558\uC138\uC694.", inputSchema: { type: "object", properties: { question: { type: "string", maxLength: 2e3 }, conditions: { type: "string", maxLength: 6e3 }, request_key: { type: "string", description: "\uAC19\uC740 \uC694\uCCAD\uC744 \uC7AC\uC2DC\uB3C4\uD560 \uB54C \uC7AC\uC0AC\uC6A9\uD558\uB294 8~80\uC790 \uC694\uCCAD ID" } }, required: ["question", "request_key"], additionalProperties: false } },
  { name: "olist_result", description: "\uB0B4 Olist \uC9C8\uBB38\uC758 \uC2E4\uD589 \uC0C1\uD0DC, \uC2E4\uC81C \uACB0\uACFC\uD45C\uC640 SQL\uC744 \uC77D\uC2B5\uB2C8\uB2E4. wait=true\uB85C \uC644\uB8CC\uB97C \uAE30\uB2E4\uB9AC\uACE0 \uC9C4\uD589 \uC911\uC774\uBA74 \uAC19\uC740 \uC791\uC5C5 ID\uB85C \uB2E4\uC2DC \uC870\uD68C\uD558\uC138\uC694. \uC644\uB8CC \uACB0\uACFC\uC758 \uACC4\uC0B0 \uAE30\uC900\uACFC \uD45C\uC2DC \uC5F4\uC744 \uD45C\uC640 \uD568\uAED8 \uC124\uBA85\uD558\uC138\uC694.", inputSchema: { type: "object", properties: { id: { type: "string" }, wait: { type: "boolean" } }, required: ["id"], additionalProperties: false } }
];
async function studyMcp(req, db) {
  if (req.method !== "POST") return new Response(null, { status: 405 });
  let rpc;
  try {
    rpc = await req.json();
  } catch {
    return new Response(null, { status: 400 });
  }
  if (!rpc || typeof rpc !== "object") return new Response(null, { status: 400 });
  const reply = (result) => Response.json({ jsonrpc: "2.0", id: rpc.id, result }, { headers: { "Cache-Control": "no-store" } });
  if (rpc.method === "server/discover") return reply({ supportedVersions: ["2026-07-28"], capabilities: { tools: {} } });
  if (rpc.method === "initialize") return reply({ protocolVersion: "2025-11-25", capabilities: { tools: {} }, serverInfo: { name: "its-study-olist", version: "1.0.0" } });
  if (rpc.method === "tools/list") return reply({ tools });
  if (rpc.id === void 0) return new Response(null, { status: 202 });
  if (rpc.method === "ping") return reply({});
  if (rpc.method !== "tools/call") return Response.json({ jsonrpc: "2.0", id: rpc.id, error: { code: -32601, message: "Unknown method" } });
  const user = req.headers.get("oai-authenticated-user-id");
  if (!user) return new Response(null, { status: 401 });
  const a = rpc.params?.arguments ?? {}, now = Date.now();
  try {
    let value;
    if (rpc.params?.name === "olist_clarify") value = clarification(a);
    else if (hasCatalogTool(rpc.params?.name)) value = catalogAnswer(rpc.params.name, a);
    else if (rpc.params?.name === "olist_ask") {
      const state = await workerState(db, now);
      if (!state.online || !state.info?.presets?.includes("C1_A4")) throw new LiveError("\uC2A4\uD130\uB514 \uB9E5 \uC2E4\uD589\uAE30\uAC00 \uC624\uD504\uB77C\uC778\uC785\uB2C8\uB2E4.", 503);
      value = await submit(db, user, { question: a.question, conditions: a.conditions ?? "", configs: ["C1_A4"], request_key: a.request_key }, now, crypto.randomUUID());
    } else if (rpc.params?.name === "olist_result" && typeof a.id === "string") {
      const deadline = now + (a.wait === true ? 18e3 : 0);
      let job = await readJob(db, user, a.id, now);
      while ((job.status === "queued" || job.status === "running") && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
        job = await readJob(db, user, a.id, Date.now());
      }
      value = job;
      if (job.result?.results) {
        value = { ...job, answer_details: job.result.results.filter((r) => r.executed).map((r) => ({
          requested_basis: job.request.conditions,
          executed_sql: r.sql,
          displayed_columns: r.columns,
          chart: chatChart(job.request.question, r.columns, r.rows, r.truncated),
          edit_hint: "\uACC4\uC0B0 \uAE30\uC900\uC774\uB098 \uBCF4\uACE0 \uC2F6\uC740 \uC5F4\uC744 \uB9D0\uC500\uD558\uC2DC\uBA74 \uAC19\uC740 \uB300\uD654\uC5D0\uC11C \uB2E4\uC2DC \uC870\uD68C\uD560 \uC218 \uC788\uC5B4\uC694."
        })) };
      }
    } else throw new LiveError("\uB3C4\uAD6C \uC774\uB984\uACFC \uC785\uB825\uC744 \uD655\uC778\uD558\uC138\uC694.");
    return reply({ content: [{ type: "text", text: JSON.stringify(value) }] });
  } catch (e) {
    return reply({ isError: true, content: [{ type: "text", text: e instanceof LiveError ? e.message : "\uC870\uD68C \uC694\uCCAD\uC744 \uCC98\uB9AC\uD560 \uC218 \uC5C6\uC2B5\uB2C8\uB2E4." }] });
  }
}
export {
  claim,
  complete,
  heartbeat,
  studyMcp
};
