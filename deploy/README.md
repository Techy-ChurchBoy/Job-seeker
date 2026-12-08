# Running the job engine on a server

This runs the same steps as the GitHub workflow, in a container, on a schedule of every 6 hours.

## Requirements
- A Linux server with Docker and Docker Compose (an Oracle Cloud Arm VM works, Ubuntu 24.04 recommended).
- Keep the server busy: Oracle may reclaim an always-free server that sits idle for 7 days.

## Setup
1. Copy the repo to the server.
2. Create `deploy/secrets.env` with the same values the GitHub secrets hold (Gemini, Gmail app password, Telegram, candidate details). Never commit it.
3. `cd deploy && docker compose up -d --build`
4. Check the logs: `docker compose logs -f jobbot`

## Notes
- The pause switch (`paused.json`) still stops every sending step.
- Outbound email uses Gmail over SMTP port 465. Check that the server allows it.
- Back up `deploy/data` off the server. Oracle's free disk can be lost if the instance is reclaimed.
- The dashboard runs as its own service (`dashboard`, port 8080). Put HTTPS in front of it, for example with Caddy, before opening it to the internet.
- Actions available on the server: pause, mark handled, retry, run now and find boards. Refresh and replies are not yet on the server.
- The Telegram webhook still runs on its current host.
