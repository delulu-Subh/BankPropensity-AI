import http from "k6/http";
import { check, fail, sleep } from "k6";
import { Trend } from "k6/metrics";

// End-to-end authenticated load profile. Run only against isolated staging.
const BASE_URL = (__ENV.BASE_URL || "").replace(/\/$/, "");
const EMAIL = __ENV.TEST_USER_EMAIL || "";
const PASSWORD = __ENV.TEST_USER_PASSWORD || "";
const VUS = Math.max(1, Number.parseInt(__ENV.VUS || "1", 10));
const JOB_TIMEOUT_SECONDS = Math.max(60, Number.parseInt(__ENV.JOB_TIMEOUT_SECONDS || "300", 10));
const trainingDuration = new Trend("ml_training_job_seconds", true);

export const options = {
  scenarios: {
    authenticated_ml_flow: {
      executor: "per-vu-iterations",
      vus: VUS,
      iterations: 1,
      maxDuration: "12m",
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{flow:authenticated_read}": ["p(95)<750"],
    "http_req_duration{flow:upload_profile}": ["p(95)<10000"],
    "http_req_duration{flow:job_submit}": ["p(95)<2000"],
    "http_req_duration{flow:single_score}": ["p(95)<2000"],
    "http_req_duration{flow:report_download}": ["p(95)<5000"],
    ml_training_job_seconds: ["p(95)<180"],
  },
};

function requireConfig() {
  if (!BASE_URL || !EMAIL || !PASSWORD) {
    throw new Error("Set BASE_URL, TEST_USER_EMAIL and TEST_USER_PASSWORD.");
  }
  if (!/^https:\/\//i.test(BASE_URL)) {
    throw new Error("BASE_URL must be HTTPS and point to isolated staging.");
  }
}

function hiddenValue(html, name) {
  const pattern = new RegExp("name=\"" + name + "\"\\s+value=\"([^\"]+)\"");
  const match = (html || "").match(pattern);
  return match ? match[1] : null;
}

function trainingCsv() {
  const rows = ["age,balance,job,contact,outcome"];
  const jobs = ["admin", "services", "retired", "technician"];
  const contacts = ["cellular", "telephone"];
  for (let i = 0; i < 360; i += 1) {
    const age = 20 + (i * 7) % 55;
    const balance = 400 + (i * 173) % 7000;
    const job = jobs[i % jobs.length];
    const contact = contacts[Math.floor(i / 2) % contacts.length];
    const positive = (age > 43 && balance > 2600 && i % 4 !== 0)
      || (job === "retired" && i % 3 !== 0)
      || i % 11 === 0;
    rows.push([age, balance, job, contact, positive ? "class_B" : "class_A"].join(","));
  }
  return rows.join("\n") + "\n";
}

function htmlDecode(value) {
  return value.replace(/&quot;/g, "\"")
    .replace(/&#34;/g, "\"")
    .replace(/&#39;/g, "'")
    .replace(/&#x27;/gi, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function pollForTraining(jobId) {
  const started = Date.now();
  let latest = null;
  while ((Date.now() - started) / 1000 < JOB_TIMEOUT_SECONDS) {
    const response = http.get(BASE_URL + "/api/v1/jobs/" + jobId, {
      headers: { Accept: "application/json" },
      tags: { flow: "job_poll", endpoint: "training-status" },
    });
    if (response.status !== 200) {
      fail("Training job status returned HTTP " + response.status + ".");
    }
    latest = response.json();
    if (latest.status === "succeeded" || latest.status === "failed" || latest.status === "cancelled") {
      break;
    }
    sleep(2);
  }
  const elapsed = (Date.now() - started) / 1000;
  trainingDuration.add(elapsed);
  if (!latest || latest.status !== "succeeded") {
    fail("Training did not succeed within " + JOB_TIMEOUT_SECONDS + " seconds. Last state: "
      + JSON.stringify(latest));
  }
  if (!latest.result || !latest.result.model_run_id) {
    fail("Successful training response did not contain model_run_id.");
  }
  return latest.result.model_run_id;
}

export default function () {
  requireConfig();

  // Login once per VU and retain the isolated session cookie.
  const loginPage = http.get(BASE_URL + "/login", {
    tags: { flow: "login", endpoint: "login-form" },
  });
  if (loginPage.status !== 200) fail("Login form returned HTTP " + loginPage.status + ".");
  const loginCsrf = hiddenValue(loginPage.body, "csrf_token");
  check(loginPage, {
    "login page is available": (r) => r.status === 200,
    "login page includes CSRF token": () => Boolean(loginCsrf),
  });
  if (!loginCsrf) fail("Login CSRF token was not rendered.");

  const login = http.post(BASE_URL + "/login", {
    email: EMAIL, password: PASSWORD, csrf_token: loginCsrf,
  }, {
    redirects: 0,
    tags: { flow: "login", endpoint: "login-submit" },
  });
  if (login.status !== 302 && login.status !== 303) {
    fail("Staging test account login failed: HTTP " + login.status + ".");
  }

  const dashboard = http.get(BASE_URL + "/workspace", {
    tags: { flow: "authenticated_read", endpoint: "dashboard" },
  });
  check(dashboard, { "authenticated dashboard returns 200": (r) => r.status === 200 });
  if (dashboard.status !== 200) fail("Authenticated dashboard returned HTTP " + dashboard.status + ".");

  // Upload a deterministic synthetic dataset using the form idempotency token.
  const uploadPage = http.get(BASE_URL + "/datasets/upload", {
    tags: { flow: "authenticated_read", endpoint: "upload-form" },
  });
  if (uploadPage.status !== 200) fail("Upload form returned HTTP " + uploadPage.status + ".");
  const csrf = hiddenValue(uploadPage.body, "csrf_token");
  const uploadToken = hiddenValue(uploadPage.body, "upload_request_key");
  if (!csrf || !uploadToken) fail("Upload form did not expose CSRF and idempotency tokens.");

  const upload = http.post(BASE_URL + "/datasets/upload", {
    csrf_token: csrf,
    upload_request_key: uploadToken,
    file: http.file(trainingCsv(), "k6-synthetic-training.csv", "text/csv"),
  }, {
    redirects: 0,
    tags: { flow: "upload_profile", endpoint: "dataset-upload" },
  });
  if (upload.status !== 302 && upload.status !== 303) {
    fail("Dataset upload/profile failed: HTTP " + upload.status + " " + String(upload.body).slice(0, 500));
  }
  const location = upload.headers.Location || "";
  const datasetMatch = location.match(/\/datasets\/([a-f0-9]{32})/);
  if (!datasetMatch) fail("Upload redirect did not contain a dataset identifier.");
  const datasetId = datasetMatch[1];

  const datasetDetail = http.get(BASE_URL + "/datasets/" + datasetId, {
    tags: { flow: "authenticated_read", endpoint: "dataset-detail" },
  });
  check(datasetDetail, { "uploaded dataset detail returns 200": (r) => r.status === 200 });
  if (datasetDetail.status !== 200) fail("Dataset detail returned HTTP " + datasetDetail.status + ".");

  // Queue one supervised job per VU. The unique idempotency key prevents accidental
  // duplicate training caused by retries within this virtual user iteration.
  const idempotencyKey = "k6-train-" + __VU + "-" + __ITER + "-" + Date.now();
  const train = http.post(BASE_URL + "/datasets/" + datasetId + "/train", {
    csrf_token: csrf,
    idempotency_key: idempotencyKey,
    target_column: "outcome",
    positive_label: "class_B",
    confirm_alternative_target: "yes",
    test_size: "0.2",
    scratch_epochs: "200",
    rf_estimators: "25",
    split_strategy: "random",
    threshold_objective: "f1",
    false_positive_cost: "1",
    false_negative_cost: "5",
  }, {
    redirects: 0,
    headers: { Accept: "application/json" },
    tags: { flow: "job_submit", endpoint: "training-submit" },
  });
  if (train.status !== 202) {
    fail("Training request was not accepted: HTTP " + train.status + " " + String(train.body).slice(0, 500));
  }
  const jobId = train.json("job_id");
  if (!jobId) fail("Training submission did not return job_id.");

  const modelId = pollForTraining(jobId);

  // Load the model-scoring page and reuse its safe training-reference JSON.
  const predictPage = http.get(BASE_URL + "/models/" + modelId + "/predict?input_mode=json", {
    tags: { flow: "authenticated_read", endpoint: "prediction-form" },
  });
  if (predictPage.status !== 200) fail("Prediction form returned HTTP " + predictPage.status + ".");
  const predictCsrf = hiddenValue(predictPage.body, "csrf_token");
  const recordMatch = String(predictPage.body).match(
    /<textarea[^>]*id="record-json-input"[^>]*>([\s\S]*?)<\/textarea>/
  );
  if (!predictCsrf || !recordMatch) fail("Prediction form is missing CSRF or reference JSON.");
  const recordJson = htmlDecode(recordMatch[1]);
  try { JSON.parse(recordJson); } catch (_) { fail("Prediction reference JSON is not valid JSON."); }

  const prediction = http.post(BASE_URL + "/models/" + modelId + "/predict", {
    csrf_token: predictCsrf,
    input_mode: "json",
    record_json: recordJson,
  }, {
    redirects: 0,
    tags: { flow: "single_score", endpoint: "single-prediction" },
  });
  check(prediction, {
    "single prediction returns 200": (r) => r.status === 200,
    "single prediction renders output": (r) => String(r.body).includes("probability-display"),
  });
  if (prediction.status !== 200 || !String(prediction.body).includes("probability-display")) {
    fail("Single-record prediction failed: HTTP " + prediction.status + ".");
  }

  const workbook = http.get(BASE_URL + "/models/" + modelId + "/metrics.xlsx", {
    tags: { flow: "report_download", endpoint: "metrics-xlsx" },
  });
  check(workbook, {
    "metrics workbook returns 200": (r) => r.status === 200,
    "metrics workbook is an XLSX": (r) => r.body && r.body.slice(0, 2) === "PK",
  });
  if (workbook.status !== 200 || !workbook.body || workbook.body.slice(0, 2) !== "PK") {
    fail("Metrics workbook download failed integrity validation: HTTP " + workbook.status + ".");
  }

  const logout = http.post(BASE_URL + "/logout", { csrf_token: predictCsrf }, {
    redirects: 0,
    tags: { flow: "logout", endpoint: "logout-submit" },
  });
  check(logout, { "logout revokes session": (r) => r.status === 302 || r.status === 303 });
  if (logout.status !== 302 && logout.status !== 303) fail("Logout returned HTTP " + logout.status + ".");
  sleep(1);
}
