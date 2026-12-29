import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate, Trend } from 'k6/metrics';

// Readiness-only benchmark. Never point this at the public free demo.
const failures = new Rate('readiness_failures');
const readinessLatency = new Trend('readiness_latency_ms', true);

export const options = {
  stages: [
    { duration: '1m', target: 2 },
    { duration: '3m', target: 5 },
    { duration: '5m', target: 10 },
    { duration: '1m', target: 0 },
  ],
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<750', 'p(99)<1500'],
    readiness_failures: ['rate<0.01'],
    readiness_latency_ms: ['p(95)<750'],
  },
};

const baseUrl = __ENV.BASE_URL || 'http://127.0.0.1:8000';

export default function () {
  const response = http.get(`${baseUrl}/health/ready`, {
    headers: { Accept: 'application/json' },
    timeout: '5s',
    tags: { endpoint: 'readiness' },
  });
  readinessLatency.add(response.timings.duration);
  const ok = check(response, {
    'readiness returns HTTP 200': (r) => r.status === 200,
    'readiness has minimal ready contract': (r) => {
      try { return r.json('status') === 'ready'; } catch (_) { return false; }
    },
  });
  failures.add(!ok);
  sleep(1);
}
