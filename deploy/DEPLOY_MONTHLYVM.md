# MonthlyVM Deployment Runbook (`151.242.187.14` — Port `8002`)

Tailored for `MonthlyVM.cloudonfire.com` where:
- `127.0.0.1:8000` = `astroallapi.service` (`/var/www/astroallapi/users.db`, `User=tushar`, `Group=www-data`)
- `127.0.0.1:8001` = `picplet.com` (`/opt/antarman-knowledge-engine`)
- **`127.0.0.1:8002`** = `chat-astroallapi.service` (`/opt/chat-astro-api`)
- `chat.astroallapi.com` DNS `A` record already points to `151.242.187.14`.

---

## 1. Upload Code Directly via SCP (Bypasses GitHub Egress Stalls)

Run on **Windows PowerShell**:

```powershell
# Package clean deploy zip (excludes venv and local DB)
Compress-Archive -Path D:\chat-astro-api\core, D:\chat-astro-api\routers, D:\chat-astro-api\templates, D:\chat-astro-api\sdk, D:\chat-astro-api\static, D:\chat-astro-api\deploy, D:\chat-astro-api\integrations, D:\chat-astro-api\main.py, D:\chat-astro-api\requirements.txt, D:\chat-astro-api\.env.example -DestinationPath D:\chat-astro-api-deploy.zip -Force

# Upload to MonthlyVM
scp D:\chat-astro-api-deploy.zip tushar@151.242.187.14:/opt/chat-astro-api/
```

---

## 2. Extract & Create Python Virtualenv on MonthlyVM (`pypi.org` Works Directly)

```bash
cd /opt/chat-astro-api
unzip -o chat-astro-api-deploy.zip
rm chat-astro-api-deploy.zip

python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt
```

---

## 3. Enable Outbound Routing to Google Gemini & Cloud TTS via Cloudflare WARP Proxy Mode

Because CloudOnFire drops direct outbound connections to `*.googleapis.com` while Cloudflare (`1.1.1.1`) connects in ~3 ms, install **Cloudflare WARP in Proxy Mode** (`127.0.0.1:40000`) — this leaves inbound SSH (`22`), Nginx (`80`/`443`), and `eth0` completely untouched and routes ONLY outbound Google API calls via Cloudflare:

```bash
# Install Cloudflare WARP on Debian 12 (Bookworm)
curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $(lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/cloudflare-client.list
sudo apt-get update && sudo apt-get install -y cloudflare-warp

# Configure local SOCKS5 proxy mode on 127.0.0.1:40000 (does NOT hijack server routing!)
warp-cli registration new
warp-cli mode proxy
warp-cli proxy port 40000
warp-cli connect

# Verify Google APIs work cleanly through local WARP proxy:
curl -I --socks5-hostname 127.0.0.1:40000 https://generativelanguage.googleapis.com
curl -I --socks5-hostname 127.0.0.1:40000 https://oauth2.googleapis.com/token
```

*(If CloudOnFire support fixes direct egress to Google IPs later, just remove `OUTBOUND_PROXY_URL` from `.env`.)*

---

## 4. Upload Google TTS Service Account & Create Production `.env`

Upload `.private/gcloud-tts-sa.json` from Windows PowerShell:

```powershell
ssh tushar@151.242.187.14 "mkdir -p /opt/chat-astro-api/.private && chmod 700 /opt/chat-astro-api/.private"
scp D:\chat-astro-api\.private\gcloud-tts-sa.json tushar@151.242.187.14:/opt/chat-astro-api/.private/gcloud-tts-sa.json
```

Create `/opt/chat-astro-api/.env` on `MonthlyVM`:

```env
APP_ENV=production
APP_BASE_URL=https://chat.astroallapi.com
APP_SECRET_KEY=<generate-with: openssl rand -hex 32>

ASTROALLAPI_BASE_URL=http://127.0.0.1:8000
ASTROALLAPI_PUBLIC_URL=https://astroallapi.com
ASTROALLAPI_DB_PATH=/var/www/astroallapi/users.db

ADMIN_EMAILS=admin@astroallapi.com
VEDICASTROAPI_BASE_URL=https://api.vedicastroapi.com/v3-json

GEMINI_API_KEY=<your-gemini-api-key>
GEMINI_DEFAULT_MODEL=gemini-flash-lite-latest

GOOGLE_TTS_SERVICE_ACCOUNT_PATH=/opt/chat-astro-api/.private/gcloud-tts-sa.json
OUTBOUND_PROXY_URL=socks5://127.0.0.1:40000
```

---

## 5. Start Service on Port `8002`, Nginx & Certbot SSL

```bash
sudo cp /opt/chat-astro-api/deploy/chat-astroallapi.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now chat-astroallapi
sudo systemctl status chat-astroallapi

sudo cp /opt/chat-astro-api/deploy/nginx-chat.astroallapi.com.conf /etc/nginx/sites-available/chat.astroallapi.com
sudo ln -sf /etc/nginx/sites-available/chat.astroallapi.com /etc/nginx/sites-enabled/chat.astroallapi.com
sudo nginx -t && sudo systemctl reload nginx

sudo certbot --nginx -d chat.astroallapi.com
```
