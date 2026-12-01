#!/usr/bin/env python3
import json
import time

def analyse(payload):
    return {
        "status": "unavailable",
        "at": time.time(),
        "error_code": "cloud_ai_disabled",
        "provider": "local_only"
    }

if __name__ == "__main__":
    print(json.dumps(analyse(None)))
