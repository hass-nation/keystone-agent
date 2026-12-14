"""Entry point: serves `harness.solve` over the competition protocol on $PORT."""

import os

import agent_config
import harness
import taskbridge

if __name__ == "__main__":
    ok, lines = agent_config.endpoint_report()
    for line in lines:
        print(line, flush=True)
    print(f"keystone: port={os.environ.get('PORT') or '(unset)'}", flush=True)
    if not ok:
        print("keystone: cannot start without MODEL_NAME", flush=True)
        raise SystemExit(2)
    print("keystone listening", flush=True)
    taskbridge.run(harness.solve)
