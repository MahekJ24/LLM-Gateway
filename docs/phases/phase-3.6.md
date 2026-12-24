# Phase 3.6 · Connect local Ollama

Read the [decision record](../adr/0004-workspaces-and-devices.md) and [workspace onboarding](phase-3.5.md) first. Back up PostgreSQL, rebuild the image and apply migration 0008_devices before switching traffic. Run a single API worker behind trusted HTTPS termination. Forward WebSocket upgrades and Authorization on /manage/connect. Allow idle connections beyond 45 seconds. Restrict direct access to the HTTP origin. Disable payload and credential logging at the proxy. A preview requiring browser login may reject CLI requests.

## Pair a Mac

Use a trusted gateway with a valid certificate. Use a recent Ollama installation with cloud features disabled (OLLAMA_NO_CLOUD=1 in the Ollama server environment, then restart it). Keep it on 127.0.0.1:11434. Verify local inference with an installed small model first. Avoid exposing that port to the network.

1. Check out phase-3-6-devices on the Mac and install uv. The script declares its own dependencies. Check that macOS Keychain is available.
2. Sign in as the workspace owner. In Devices, enter a name and choose Add device. Keep the single-use code private. If it expires after five minutes, revoke the entry and create another.
3. In the checkout, substitute your gateway origin below. Enter the code at the hidden prompt.

```sh
uv run src/connector.py login https://gateway.example.com
uv run src/connector.py start https://gateway.example.com --capacity 1
```

4. Confirm only the installed model names you want to advertise. The credential lives in the OS keyring under llm-gateway, keyed by gateway origin. Pairing again on this machine for the same origin replaces the saved credential. Revoke old entries first.
5. Refresh Devices. Verify the device ID and name. Approve cloud transit for the desired model. The gateway operator can see requests and replies. Approval persists for this device and model name. Revoke the device to withdraw it. Restart the connector to change its local selection.
6. In Applications, select the device-specific model, remove mock/echo for a device-only test of inference, keep local_only and disable fallback. Save. Try a non-sensitive prompt in Playground. The same model ID works with a normal application key and /v1/chat/completions. No SDK change is needed.
7. Stop the connector with Ctrl-C. Refresh and confirm Offline. A manual request should fail with device_unavailable. Restart to reconnect. Revoke in Devices to invalidate the credential and disable all associated models. Update affected applications.

## Privacy and limits

Cloud transit is required and approved per device model. The cloud endpoint rejects unsupported device_only residency fields. Never send sensitive payloads to this endpoint if they must remain on the device. A registered machine is a trust boundary. The gateway cannot attest to its hardware, runtime or model identity. Both the owner and machine operator must be trusted.

The CLI supports simple local text model tags up to 90 characters. Remote metadata and cloud tags are rejected. No tool execution, model downloads, streaming or structured output on device models. The initial 2,048 context budget uses the gateway's conservative byte check. Default generation limit is 512. Capacity is 1–4 with five waiting slots. Start at one on an 8 GB Mac. Heartbeats run every 15 seconds and inactivity expires after 45 seconds. Reconnect uses jitter up to 60 seconds.

Explicit model assignment is the application-to-device permission. The gateway checks workspace, device, key and policy again before dispatch. A disconnected device before dispatch can trigger permitted fallback. Interrupted or timed-out device work is never automatically replayed. Revocation cannot recall data already sent. The connector sends only inference fields and a random job identifier to local processing. Device IDs are recorded on attempts. Devices shows active work and 24-hour attempt counts. Operational events track connects, disconnects and revocations. Prometheus uses bounded provider labels.

## Verification

Run the existing isolated PostgreSQL test setup and then the following commands. The WSS test creates an ephemeral certificate using OpenSSL and exercises a real loopback socket with a simulated Ollama HTTP boundary. No provider key is required.

```sh
uv run pytest -q tests/test_devices.py tests/test_device_flow.py
uv run pytest -q
```

Before public rollout, verify the actual reverse proxy, keychain, sleep and wake behavior, local-only Ollama configuration, hardware limits and model quality on a real Mac. Distributed coordination, background services, mTLS and strict device-local execution remain future work.
