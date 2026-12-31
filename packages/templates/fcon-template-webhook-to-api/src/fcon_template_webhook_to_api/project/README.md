# Webhook to API

A Feather Connect project started from the template `webhook-to-api`: a system tells the hub that a
record changed by a webhook, a call to the hub's address signed with a secret the two share; the hub
fetches the record from the system's JSON web API and writes it to a second API. Its example takes
the word of ERP 1, the simulated ERP that comes with Feather Connect's checkout, that a material
changed, fetches the material from ERP 1 and sets it as an item of POS 1, the simulated point of
sale. It is yours to change: a later version of the template never changes it.

## What it does

| Flow | Reads | Sends to | Writes |
|---|---|---|---|
| `materials-to-pos` | the dataset `materials`: each material a webhook names, fetched from the ERP | the route `items-to-pos` | `PUT /api/items/{material}` at the POS |

- The webhook's address is `POST /hooks/<your package>.materials` on the hub. Its body names the
  material, `{"id": "evt-1", "key": "TEA-001"}`: `id` is the event's own id, so the same event sent
  twice is taken once; several events may be sent in one call as a list.
- Each call is signed: an HMAC-SHA256 of its exact body, made with the secret `erp_webhook`, in the
  header `X-Fcon-Signature: sha256=<hex>`. The hub answers every call it can't verify 401 and takes
  nothing from it.
- The hub fetches each named material from the ERP at `/api/materials/{material}`, keeps it, and
  sets it at the POS. The flow has no schedule: each webhook starts it.
- A material the ERP answers "not found" for is deleted from the hub; the POS keeps its item, since
  the route does not send deletes.
- To take another system's webhook, change the path of one record (`one=`), the key and the route in
  `src/<your package>/flows.py`.

| Connection | Side | Signs in with |
|---|---|---|
| `erp` | read | OAuth2 client details: a client id and secret; and the webhook's secret `erp_webhook` |
| `pos` | write | OAuth2 refresh token: a client id and secret, and the refresh token |

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the settings, in git: ERP 1's and POS 1's addresses, no secret
.env.example              copy it to .env (git-ignored): your own hub's address and token
src/webhook_to_api/       the flow and the route's transform (flows.py)
tests/                    the tests, with simulated ERP records: fcon test
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. ERP 1 and POS 1 are the simulated ERP and POS that come with the checkout. ERP 1 sends no
webhooks itself: step 9 signs and sends one by hand, as the ERP would.

### Part 1: run it on your own hub

Your own hub is a server and a worker on this machine, `http://127.0.0.1:8088`. If you have none yet,
start one and make its token: `docs/project-commands.md` in the checkout, "Your own hub".

**1. Name the checkout, the `fcon` command, and your hub's own.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
function hub { $input | docker compose -f "$checkout\compose.yaml" --profile hub exec -T hub-server fcon @args }    # fcon on your hub
```

**2. Start the simulator** in a window of its own, and leave it running:

```powershell
docker compose -f "$checkout\simulator\compose.yaml" up --build    # ERP 1 and POS 1 on http://127.0.0.1:8131
```

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\materials-webhook; Set-Location D:\Trials\materials-webhook
fcon new --template webhook-to-api
```

**4. Check it and run its tests.**

```powershell
fcon check
fcon test
```

**5. Put it on your hub.** Put your token in `.env`; `fcon dev` builds the project, puts it on your
hub and runs a flow. This first try stops before the run: it names the settings and secrets the
connections still need.

```powershell
Copy-Item .env.example .env
notepad .env                # FCON_ENV_DEV_TOKEN=<your token>
fcon dev materials-to-pos
```

**6. Give your hub its connections, and run the flow.** Set them on your hub's **Connections** page,
or with these commands. The worker runs in Docker, so it finds the simulator at
`host.docker.internal`:

```powershell
hub connections set erp read.sign_in    client_details --reason trial
hub connections set erp read.base_url   http://host.docker.internal:8131/systems/erp-1/ --reason trial
hub connections set erp read.token_url  http://host.docker.internal:8131/systems/erp-1/oauth/token --reason trial
hub connections set erp read.client_id  fcon-erp-1 --reason trial
hub connections set pos write.sign_in   refresh_token --reason trial
hub connections set pos write.base_url  http://host.docker.internal:8131/systems/pos-1/ --reason trial
hub connections set pos write.token_url http://host.docker.internal:8131/systems/pos-1/oauth/token --reason trial
hub connections set pos write.client_id fcon-pos-1 --reason trial
"erp-1-client-secret" | hub connections set-secret erp read.client-secret --reason trial
"pos-1-client-secret" | hub connections set-secret pos write.client-secret --reason trial
"pos-1-refresh-token" | hub connections set-secret pos write.refresh-token --reason trial
"the-webhook-secret" | hub connections set-secret erp erp_webhook --reason trial
```

```powershell
fcon dev materials-to-pos
```

It says it read nothing, as no webhook has named a material yet. The flow is on your hub, ready for one.

**7. Change a material.** On the simulator's control page, `http://127.0.0.1:8131/`, rename ERP 1's
`TEA-001` to "Masala chai".

**8. Switch the flow on, and name the hub's address and the secret**, the value set on the connection
`erp`:

```powershell
hub settings set materials-webhook.materials-to-pos on on --reason trial
$hub = "http://127.0.0.1:8088"             # your own hub; later, your server's address
$secret = "the-webhook-secret"             # the value of erp_webhook
```

**9. Send the webhook**, signed as the ERP would sign it:

```powershell
$body = '{"id": "evt-1", "key": "TEA-001"}'
$hmac = New-Object System.Security.Cryptography.HMACSHA256 (,[Text.Encoding]::UTF8.GetBytes($secret))
$signature = "sha256=" + (($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body)) | ForEach-Object { $_.ToString("x2") }) -join "")
Invoke-RestMethod -Method Post -Uri "$hub/hooks/materials-webhook.materials" -ContentType "application/json" -Headers @{ "X-Fcon-Signature" = $signature } -Body $body
```

The hub answers that it took 1 event. Within a moment POS 1's control page shows `TEA-001` as
"Masala chai". A call with a wrong signature is answered 401, and nothing changes.

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\materials-webhook-0.1.0.fcon` to
the administrator, who publishes and installs it under **Packages**, then sets the connections under
**Connections**:

| Connection | Setting | Value |
|---|---|---|
| `erp` | `read.sign_in` | `client_details` |
| `erp` | `read.base_url` | the ERP's address, such as `http://simulator:8131/systems/erp-1/` |
| `erp` | `read.token_url` | its token address, such as `http://simulator:8131/systems/erp-1/oauth/token` |
| `erp` | `read.client_id`, secret `read.client-secret` | the client's details |
| `erp` | secret `erp_webhook` | the webhook's secret, the same value the ERP signs with: `fcon connections set-secret erp erp_webhook` |
| `pos` | `write.sign_in` | `refresh_token` |
| `pos` | `write.base_url` | the POS's address, such as `http://simulator:8131/systems/pos-1/` |
| `pos` | `write.token_url` | its token address, such as `http://simulator:8131/systems/pos-1/oauth/token` |
| `pos` | `write.client_id`, secrets `write.client-secret` and `write.refresh-token` | the client's details and the refresh token |

A trial on the simulator signs in over plain http, which the server and the worker must both
allow, for a trial only: `FCON_SIGN_IN_ALLOW_HTTP=true` in `deploy/.env` reaches the worker, and a
file beside `compose.yaml`, such as `compose.http.yaml`, gives it to the server, so the connection's
page takes the simulator's addresses (name both files in every `docker compose` command):

```yaml
services:
  server:
    environment:
      FCON_SIGN_IN_ALLOW_HTTP: "true"
```
 Then switch the version on, test the connections, and switch the
flow on under **Flows**. A webhook is sent as in step 9, to your server's address.
