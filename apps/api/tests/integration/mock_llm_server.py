from __future__ import annotations

import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

EXPECTED_API_KEY = os.environ.get("MOCK_LLM_API_KEY", "").strip()

CPP_ADD_SOLUTION = r"""#include <iostream>
using namespace std;
int main() {
  long long a, b;
  if (cin >> a >> b) cout << (a + b) << "\n";
  return 0;
}
"""

CPP_CE_SOLUTION = r"""#include <iostream>
int main() {
  undeclared_symbol_here();
  return 0;
}
"""

CPP_WA_ADD_PLUS_1 = r"""#include <iostream>
using namespace std;
int main() {
  long long a, b;
  if (cin >> a >> b) cout << (a + b + 1) << "\n";
  return 0;
}
"""

CPP_WA_SUB = r"""#include <iostream>
using namespace std;
int main() {
  long long a, b;
  if (cin >> a >> b) cout << (a - b) << "\n";
  return 0;
}
"""

PY_ADD_GENERATOR = r"""import random, sys
parts = sys.stdin.read().split()
tier = parts[0] if parts else "small"
seed = int(parts[1]) if len(parts) > 1 else 1
rng = random.Random(seed)
if tier == "small":
    a, b = rng.randint(1, 10), rng.randint(1, 10)
elif tier == "edge":
    edges = [(0, 0), (0, 1000000000), (1000000000, 0), (-1000000000, 1000000000), (1, -1)]
    a, b = edges[seed % len(edges)]
else:
    a, b = rng.randint(100000000, 1000000000), rng.randint(100000000, 1000000000)
print(a, b)
"""

CPP_SUM_N_OPTIMAL = r"""#include <iostream>
using namespace std;
int main() {
  long long n;
  if (cin >> n) cout << (n * (n + 1) / 2) << "\n";
  return 0;
}
"""

CPP_SUM_N_BUGGY_LARGE_SMALL = r"""#include <iostream>
using namespace std;
int main() {
  long long n;
  if (cin >> n) {
    long long ans = n * (n + 1) / 2;
    if (n >= 6) ans += 7;
    cout << ans << "\n";
  }
  return 0;
}
"""

CPP_SUM_N_BRUTE_FORCE = r"""#include <iostream>
using namespace std;
int main() {
  long long n;
  if (cin >> n) {
    long long s = 0;
    for (long long i = 1; i <= n; ++i) s += i;
    cout << s << "\n";
  }
  return 0;
}
"""

PY_SUM_N_GENERATOR = r"""import random, sys
parts = sys.stdin.read().split()
tier = parts[0] if parts else "small"
seed = int(parts[1]) if len(parts) > 1 else 1
rng = random.Random(seed)
if tier == "small":
    n = 6 + (seed % 5)
elif tier == "edge":
    edges = [1, 2, 3, 100, 100000]
    n = edges[seed % len(edges)]
else:
    n = rng.randint(50000, 100000)
print(n)
"""

CPP_SLOW_ON_LARGE = r"""#include <iostream>
#include <time.h>
using namespace std;
static long long cpu_ms() {
  struct timespec ts;
  clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &ts);
  return static_cast<long long>(ts.tv_sec) * 1000LL + static_cast<long long>(ts.tv_nsec) / 1000000LL;
}
int main() {
  long long a, b;
  if (!(cin >> a >> b)) return 0;
  if (a >= 100000000LL) {
    long long start = cpu_ms();
    volatile unsigned long long spin = 0;
    while (cpu_ms() - start < 870LL) {
      spin += 1;
    }
    if (spin == 0) cout << "";
  }
  cout << (a + b) << "\n";
  return 0;
}
"""


def _build_reply(prompt_text: str) -> str:
    if "[TASK:ANALYZE_SPJ]" in prompt_text:
        if "[SCENARIO:SPJ_CONSTRUCTIVE]" in prompt_text:
            return json.dumps(
                {
                    "requires_spj": True,
                    "reason": "Constructive problem accepts multiple valid outputs and requires a Testlib Special Judge.",
                }
            )
        return json.dumps(
            {
                "requires_spj": False,
                "reason": "Unique deterministic answer compatible with standard checker.",
            }
        )

    if "[TASK:GENERATE_SOLUTION]" in prompt_text:
        if "[SCENARIO:HARD_BF_PASS]" in prompt_text:
            return json.dumps({"language": "cpp17", "code": CPP_SUM_N_OPTIMAL})
        if "[SCENARIO:HARD_BF_MISMATCH]" in prompt_text:
            return json.dumps({"language": "cpp17", "code": CPP_SUM_N_BUGGY_LARGE_SMALL})
        if "[SCENARIO:REPAIR_PASS_ON_2]" in prompt_text:
            return json.dumps({"language": "cpp17", "code": CPP_CE_SOLUTION})
        if "[SCENARIO:REPAIR_FAIL_3]" in prompt_text:
            return json.dumps({"language": "cpp17", "code": CPP_WA_SUB})
        if "[SCENARIO:SLOW_LARGE_OVER_08X]" in prompt_text:
            return json.dumps({"language": "cpp17", "code": CPP_SLOW_ON_LARGE})
        return json.dumps({"language": "cpp17", "code": CPP_ADD_SOLUTION})

    if "[TASK:REPAIR_SOLUTION]" in prompt_text:
        if "[SCENARIO:REPAIR_PASS_ON_2]" in prompt_text:
            if "Repair Attempt: 1" in prompt_text:
                return json.dumps({"language": "cpp17", "code": CPP_WA_ADD_PLUS_1})
            return json.dumps({"language": "cpp17", "code": CPP_ADD_SOLUTION})
        if "[SCENARIO:REPAIR_FAIL_3]" in prompt_text:
            return json.dumps({"language": "cpp17", "code": CPP_WA_ADD_PLUS_1})
        return json.dumps({"language": "cpp17", "code": CPP_ADD_SOLUTION})

    if "[TASK:GENERATE_INPUT_GENERATOR]" in prompt_text:
        if "[SCENARIO:HARD_BF_PASS]" in prompt_text or "[SCENARIO:HARD_BF_MISMATCH]" in prompt_text:
            return json.dumps({"language": "python3", "code": PY_SUM_N_GENERATOR})
        return json.dumps({"language": "python3", "code": PY_ADD_GENERATOR})

    if "[TASK:GENERATE_BRUTE_FORCE]" in prompt_text:
        return json.dumps({"language": "cpp17", "code": CPP_SUM_N_BRUTE_FORCE})

    return json.dumps({"language": "cpp17", "code": CPP_ADD_SOLUTION})


class MockLlmHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/healthz":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/v1/chat/completions":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        if EXPECTED_API_KEY:
            auth_header = self.headers.get("Authorization", "")
            if auth_header != f"Bearer {EXPECTED_API_KEY}":
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid api key"})
                return

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
            return

        messages = body.get("messages") or []
        prompt_text = "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
        content = _build_reply(prompt_text)
        model = str(body.get("model") or "mock-deepseek")
        self._send_json(
            HTTPStatus.OK,
            {
                "id": "chatcmpl-mock",
                "object": "chat.completion",
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
            },
        )

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    host = os.environ.get("MOCK_LLM_HOST", "0.0.0.0")
    port = int(os.environ.get("MOCK_LLM_PORT", "18080"))
    server = ThreadingHTTPServer((host, port), MockLlmHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
