import http from "k6/http";
import { check, sleep } from "k6";

const BASE_URL = (__ENV.BASE_URL || "").replace(/\/$/, "");
const EMAIL = __ENV.TEST_USER_EMAIL || "";
const PASSWORD = __ENV.TEST_USER_PASSWORD || "";

export const options = {
  scenarios: {
    authenticated_baseline: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: "1m", target: 10 },
        { duration: "5m", target: 10 },
        { duration: "30s", target: 0 },
      ],
      gracefulRampDown: "30s",
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{flow:login}": ["p(95)<1000"],
    "http_req_duration{flow:authenticated_read}": ["p(95)<750"],
  },
};

let sessionReady = false;

function readCsrfToken(html) {
  const match =
    html.match(/name=["']csrf_token["']\s+value=["']([^"']+)["']/i) ||
    html.match(/value=["']([^"']+)["']\s+name=["']csrf_token["']/i);
  return match ? match[1] : null;
}

export default function () {
  if (!BASE_URL || !EMAIL || !PASSWORD) {
    throw new Error("Set BASE_URL, TEST_USER_EMAIL and TEST_USER_PASSWORD.");
  }

  if (!sessionReady) {
    const loginPage = http.get(`${BASE_URL}/login`, {
      tags: { flow: "login", endpoint: "login-form" },
    });
    const csrf = readCsrfToken(loginPage.body || "");
    check(loginPage, {
      "login form returned 200": (response) => response.status === 200,
      "login form included CSRF token": () => Boolean(csrf),
    });

    const login = http.post(
      `${BASE_URL}/login`,
      { email: EMAIL, password: PASSWORD, csrf_token: csrf },
      {
        redirects: 0,
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        tags: { flow: "login", endpoint: "login-submit" },
      }
    );
    const accepted = check(login, {
      "login accepted": (response) => response.status === 302 || response.status === 303,
    });
    if (!accepted) {
      return;
    }
    sessionReady = true;
  }

  const paths = [
    "/",
    "/datasets",
    "/models",
    "/jobs",
    "/api/v1/datasets",
    "/api/v1/models",
  ];
  for (const path of paths) {
    const response = http.get(`${BASE_URL}${path}`, {
      tags: { flow: "authenticated_read", endpoint: path },
    });
    check(response, {
      [`${path} returned success`]: (result) => result.status === 200,
    });
  }
  sleep(1);
}
