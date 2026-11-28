// Smoke test: short, light load to prove the whole stack works under concurrency
// and to record baseline numbers BEFORE the rate limiter exists.
//
// Run with:  docker compose run --rm k6 run /scripts/smoke.js

import http from 'k6/http';
import { check } from 'k6';

// Inside the Compose network, nginx is reachable by its service name.
const BASE_URL = __ENV.BASE_URL || 'http://nginx';

export const options = {
  // 10 "virtual users" (VUs). Each one loops: send a request, wait for the
  // response, send the next. So the request rate depends on how fast the
  // server answers. This is a "closed" model, which is fine for a smoke test.
  vus: 10,
  duration: '10s',

  // Thresholds turn the test into pass/fail. k6 exits with an error code if
  // any is crossed, so it can be used in CI later.
  thresholds: {
    http_req_failed: ['rate<0.01'],     // fewer than 1% of requests fail
    http_req_duration: ['p(95)<100'],   // 95% of requests finish within 100 ms
  },
};

// Each VU runs this function over and over until the test ends.
export default function () {
  const res = http.get(`${BASE_URL}/v1/search?q=smoke`);

  // check() records pass/fail per condition, but does NOT stop the test.
  check(res, {
    'status is 200': (r) => r.status === 200,
    'has instance header': (r) => r.headers['X-Instance-Id'] !== undefined,
  });
}
