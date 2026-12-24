# Phase 3.5 · Owner console

For new installations use the [Phase 6.1 invitation flow](phase-6.1.md). This historical guide describes legacy owner provisioning.

Follow the [Compose startup instructions](../../README.md#start-locally). The migration upgrades existing deployments to 0007_workspace. Back up PostgreSQL before upgrading. Existing CLI applications and their history remain unassigned. Matching an old name never grants access.

## First sign-in

Run this once per new owner on the gateway host, in a private terminal.

```sh
docker compose exec -T api python -m llm_gateway.cli owner you@example.com "My workspace"
```

Save the generated owner secret in a password manager. Email identifies the account. No email is sent. Open the console over localhost or trusted HTTPS, click **Sign in** and paste the owner secret. Signed-out charts are illustrative. Signed-in activity comes from the selected application.

Each owner has one workspace in this release. There is no public signup, invitation flow or self-service recovery. The server stores hashes of high-entropy authentication secrets. The browser keeps the one-hour session in memory. Sign out to invalidate it immediately. Refreshing the page requires a new sign-in.

## Connect an application

1. Create a development application, select mock/echo and keep local_only. An application represents a caller such as a Django backend. No callback URL or code upload is required.
2. Try the playground. It uses a temporary credential under the same application policy. Real providers may incur charges.
3. Issue a named gateway key. Copy it once into the backend's secret store as GATEWAY_KEY. Never embed this key in public browser code.
4. Run this example from the gateway host with the environment variable set. Look for the request in the console.

```python
import os
import httpx

response = httpx.post(
    "http://localhost:3000/v1/chat/completions",
    headers={"Authorization": "Bearer " + os.environ["GATEWAY_KEY"]},
    json={"model": "mock/echo", "messages": [{"role": "user", "content": "Hello"}]},
    timeout=30,
)
response.raise_for_status()
print(response.json())
```

Rotate keys by issuing a replacement, deploying it, then revoking the old key. Model and routing changes apply to existing keys. Use separate applications for development and production. Environment labels alone provide no isolation.

## Provider trust

The operator controls [provider credentials](../providers.md) and can access the gateway process and its inputs. Only use a deployment you trust. The console never needs your Gemini credential. By default new workspaces can only use the mock. To grant additional registered models at provisioning time, repeat --model for each canonical ID, including mock/echo if needed. Request restrictions can only narrow application permissions. Cross-provider fallback requires explicit authorization.

Local routing refers to the gateway host. Running a gateway remotely still transmits prompts to that host. Remote Ollama connectivity, hosted credential custody and delegated team access are outside this release.
