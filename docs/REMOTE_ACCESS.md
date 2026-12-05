# Remote access

Tesla Intelligence Core can be used entirely on your local network. Remote access is optional.

For the in-car use case, see **[Tesla in-car browser access](TESLA_BROWSER.md)**. On the development setup, the Tesla browser would not load the Pi's local/private URL, while the PIN-protected public HTTPS Funnel route did work. Vehicle/software/network behavior can vary.

> The dashboard can contain personal vehicle history. Treat it accordingly.

## Option 1: private Tailscale access

Keep the core listener on loopback. If the Pi and phone are enrolled in the same tailnet, publish the local service over private HTTPS.

```bash
sudo tailscale serve --bg http://127.0.0.1:8766
```

Copy the HTTPS URL printed by Serve into the app's private route. Restrict access in your tailnet policy to the devices or users who need the dashboard. See the [Tailscale Serve reference](https://tailscale.com/docs/reference/tailscale-cli/serve).

For a single machine with SSH access, use `ssh -N -L 8766:127.0.0.1:8766 user@core-host` and open `http://127.0.0.1:8766` on that client.

## Option 2: public Tailscale Funnel + PIN gateway

Tesla Intelligence Core includes a small PIN gateway intended for optional Funnel access.

Expected path:

```text
Internet HTTPS
      ↓
Tailscale Funnel
      ↓
127.0.0.1:8777
      ↓
PIN gateway
      ↓
127.0.0.1:8766
```

### Configure the PIN

```bash
cd /opt/ghost-tesla-ai
./venv/bin/python -m ghost_tesla_ai.funnel_pin_setup
```

Do not paste the PIN into logs, screenshots or GitHub issues.

### Start the gateway

```bash
sudo systemctl enable --now ghost-tesla-ai-funnel-gateway.service
```

### Point Funnel at the gateway

```bash
sudo tailscale funnel --bg http://127.0.0.1:8777
```

### Verify

```bash
tailscale funnel status
curl -I http://127.0.0.1:8777/
sudo systemctl status ghost-tesla-ai-funnel-gateway.service --no-pager
```

## Important

Do **not** configure public Funnel traffic directly to:

```text
8766
```

if you expect the PIN gateway to protect the dashboard.

The raw dashboard/API should be treated as private LAN/tailnet access.

## PIN storage

The PIN itself is not stored as plaintext.

The gateway record uses:
- `scrypt`;
- random salt;
- session signing secret.

Runtime file:

```text
/var/lib/ghost-tesla-ai/funnel_pin.json
```

The authenticated browser receives a Secure / HttpOnly session cookie.

## Troubleshooting

Gateway logs:

```bash
sudo journalctl -u ghost-tesla-ai-funnel-gateway.service -n 100 --no-pager
```

Dashboard check:

```bash
curl -fsS http://127.0.0.1:8766/api/health
```

Gateway check:

```bash
curl -I http://127.0.0.1:8777/
```

Funnel status:

```bash
tailscale funnel status
```

See also: [Troubleshooting](TROUBLESHOOTING.md).
