"""Entry point: serves `harness.solve` over the competition protocol on $PORT."""

import os

import harness
import taskbridge

if __name__ == "__main__":
    print(
        f"keystone listening: model={os.environ.get('MODEL_NAME')} "
        f"port={os.environ.get('PORT')}",
        flush=True,
    )
    taskbridge.run(harness.solve)
