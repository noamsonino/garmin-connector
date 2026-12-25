# Garmin connector for Claude

Lets Claude, including Claude Duet, use your own Garmin Connect data. Ask things like "How did I
sleep this week?", "Am I recovered enough to train?" or "Plan an interval run for Tuesday".

It is a small [MCP](https://modelcontextprotocol.io) server that you run yourself, for one Garmin
account. Your data does not pass through anyone else's connector service.

> Not affiliated with Garmin or Anthropic. Garmin has no official API for personal use, so this
> relies on the unofficial [`garminconnect`](https://github.com/cyberjunky/python-garminconnect)
> library. A change at Garmin can break it.

## What Claude can do

| Read | Change |
| --- | --- |
| Daily overview, sleep, health trends | Create a running or cycling workout |
| Training status, VO2 max, race predictions | Schedule or unschedule a workout |
| Activities with laps and heart rate zones | Delete a saved workout |
| Personal records, body composition | |
| Saved and scheduled workouts | |

It has no tool that changes or deletes recorded activities or health data. What you see depends on
what your watch records.

## What you need

- A computer that stays on: a Mac, or Linux with systemd. On anything else, keep
  `garmin-connector serve` running yourself.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which also installs Python if needed.
- A public `https://` address that leads to that computer. Claude connects from the cloud, so an
  address that only works on your home network is not enough. See step 4.

## Set up

1. Install it.

   ```bash
   uv tool install git+https://github.com/noamsonino/garmin-connector
   ```

2. Log in to Garmin. Your password goes to Garmin only and is not saved. If you normally sign in
   with Google or Apple, first set a Garmin password with "Forgot password" on Garmin's site.

   ```bash
   garmin-connector login
   ```

3. Keep it running in the background, now and after every restart.

   ```bash
   garmin-connector service install
   ```

   It listens on port 8787, on this computer only. To use another port, add `--port 9000`.
   On Linux, also run `loginctl enable-linger` so it starts before anyone logs in.

4. Give it a public HTTPS address on the standard port (443). Any reverse proxy or tunnel that
   forwards to `http://127.0.0.1:8787` works. With [Tailscale](https://tailscale.com), for example:

   ```bash
   tailscale funnel --bg 8787
   ```

   Check it by opening `https://<your address>/healthz`. It should show `{"ok":true}`.

5. Show the API key that Claude will need. Treat it like a password.

   ```bash
   garmin-connector key
   ```

6. In a web browser, open <https://claude.ai/customize/connectors> and choose **+ Add**, then
   **Add custom connector**. Enter `https://<your address>/mcp`. The form has several versions:
   - **It offers "API key":** paste the key and send it as **Authorization: Bearer**.
   - **It offers "Request headers"** (maybe under **Advanced**): add a header named `Authorization`
     with the value `Bearer <your key>`.

   Use the website even if you want it for Duet. The form in the Duet app has no place for a key.

7. Ask Claude: "Use Garmin to show how I slept last night."

## Security

- Anyone with the API key can read your Garmin data and change your saved workouts. Never put it in
  a chat, a screenshot or a public file.
- Every request without the key is refused, except `/healthz`, which only says the server is up.
- The Garmin login tokens and the API key are in `~/.garmin-connector`, readable only by your user.
  The tokens give wider access to your Garmin account than this connector does.
- Data Claude asks for is sent to Anthropic, and passes through whichever proxy or tunnel you chose.
- Each person should run their own copy. Do not share one between people.

## If something goes wrong

| Problem | Fix |
| --- | --- |
| "Garmin is not logged in" | `garmin-connector login` |
| "Rate limiting", or error 429 | Wait an hour before trying again |
| Not sure if Garmin works | `garmin-connector check` |
| Claude cannot connect | Open `https://<your address>/healthz`. If it fails, check the tunnel, then the log: `~/.garmin-connector/server.log` on a Mac, `journalctl --user -u garmin-connector` on Linux |
| The API key leaked | `garmin-connector key --rotate`, then `garmin-connector service install` to restart, then remove the connector in Claude and add it again |

**Update:** `uv tool upgrade garmin-connector`, then `garmin-connector service install`.

**Remove:** `garmin-connector service uninstall`, then `uv tool uninstall garmin-connector`. Delete
`~/.garmin-connector`, close the tunnel, and remove the connector in Claude.

## Development

```bash
uv run pytest
```

The tests use a fake Garmin account, so they need no login. To keep private files somewhere else,
set `GARMIN_CONNECTOR_HOME`.

## License

[MIT](LICENSE)
