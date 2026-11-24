# StockWise final version (v10): step-by-step guide

This guide does three things, in order:

1. Sets up **SonarQube Cloud** and runs a **first scan on our current code**, to get the "initial results" the assignment asks for.
2. Uploads **v10**, which fixes the security findings, makes **YOLO** run on the website, and makes the **low-stock email** work. The pipeline then **tests, scans and deploys it automatically**.
3. Checks the final scan (**0 vulnerabilities**) and the live site.

## What changed in v10

| Area | v9 | v10 |
|---|---|---|
| YOLO shelf scan | A laptop script that needed a large PyTorch install | Built into the website. The owner opens **Shelf scan**, uploads a photo and sees boxes and counts. It runs on Azure using ONNX Runtime, with no laptop setup. |
| Low-stock email | Needed Azure Communication Services, which did not work | The app writes a `LOW_STOCK` line to its log. An **Azure Monitor alert rule** emails `ALERT_EMAIL` within about 10 minutes. No new service or password is needed. |
| Security | — | CSRF tokens on every form; redirects after sign-in go only to a fixed list of our pages; API input is type-checked, which blocks NoSQL injection; no password is written in the code; debug mode is off by default; errors are logged instead of silently ignored. |
| CI/CD | Test, then deploy | Test with coverage, then **SonarQube Cloud scan**, then deploy. Actions are pinned to commit SHAs. The pipeline checks the deployment secrets before deploying. |
| Tests | 113 | **131**, with 92% code coverage |

**Who does what:** Clement owns the GitHub repository and the Azure subscription, so he does Parts A and B. Do Parts C to F together.

---

## Part A. GitHub secrets (Clement, 5 minutes)

GitHub → **Capstone-Project-CAA900NCE** → **Settings** → **Secrets and variables** → **Actions**. The list must contain all of these. Add any that are missing with **New repository secret**.

| Secret | Value |
|---|---|
| `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | Already there from October (passwordless sign-in to Azure) |
| `OWNER_EMAIL` | The email Michael (the owner) signs in with |
| `OWNER_PASSWORD` | The owner password, 12 or more characters. If you forgot it, choose a new one: the app updates it at the next deployment. |
| `FLASK_SECRET_KEY` | A long random value. On a Mac: `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `ALERT_EMAIL` | The email that receives the **low-stock** and **server-error** alerts |
| `STRIPE_SECRET_KEY` | Stripe **test** secret key (`sk_test_...`) for the online deposit. Stripe dashboard → **Developers → API keys** (Test mode on). Optional: without it, customers pay at pickup. A live key (`sk_live_`) is refused. |

You add `SONAR_TOKEN` in Part B.

---

## Part B. Set up SonarQube Cloud (15 minutes)

SonarQube Cloud must be installed on the GitHub account that **owns** the repository, and repository secrets can only be added by the owner. The team repository belongs to **Emes101** (Clement). If Clement is not available, Halimat scans **her own copy** of the repository: same code, same pipeline. The pipeline deploys only from the team repository, so the copy only tests and scans.

### B1. Halimat's copy of the repository (skip if Clement does Part B on Emes101)

1. GitHub (signed in as **Halimatcd**) → **+** → **New repository** → name `Capstone-Project-CAA900NCE` → **Private** → do **not** add a README → **Create repository**.
2. In Terminal:
   ```bash
   cd ~/Capstone-Project-CAA900NCE
   git remote add halimat https://Halimatcd@github.com/Halimatcd/Capstone-Project-CAA900NCE.git
   git push halimat main
   ```

### B2. Connect SonarQube Cloud

Do this as the owner of the repository you scan: **Halimatcd** for her copy, or **Emes101** for the team repository.

1. **https://sonarcloud.io** → **Log in** → **GitHub** (as that account).
2. **+** → **Analyze new project** → **Import an organization** → on GitHub, install **SonarQube Cloud** on **that same account** → **Only select repositories** → **Capstone-Project-CAA900NCE** → **Install**.
3. Keep the suggested organization key → **Free** plan → **Create organization**. Tick the repository → **Set up** → **Previous version** → **Create project**.
4. **Switch off Automatic Analysis.** Project → **Administration** → **Analysis Method** → **Automatic Analysis: off**. This step is required.
5. On the same page, click **GitHub Actions** and copy the **SONAR_TOKEN** value.
6. Project → **Information**: note the **Organization Key** and the **Project Key**.

### B3. Add the token and keys to that repository

GitHub → that repository → **Settings** → **Secrets and variables** → **Actions**:

- **Secrets** tab → **New repository secret**: `SONAR_TOKEN` = the token
- **Variables** tab → **New repository variable**:
  - `SONAR_ORGANIZATION` = the Organization Key (for example `halimatcd`)
  - `SONAR_PROJECT_KEY` = the Project Key (for example `Halimatcd_Capstone-Project-CAA900NCE`)

No file needs editing: the pipeline reads these values. A repository without `SONAR_TOKEN` (for example, the team repository until Clement adds it) still runs the tests and deploys; it only skips the scan.

---

## Part C. First scan of our current code (both, 15 minutes)

This scan runs on the code that is live today (v9). Its results are the **"initial scan results"** for the report.

Unzip `stockwise-final-v10.zip` into **Downloads**. In Terminal, paste these **one line at a time**:

```bash
cd ~/Capstone-Project-CAA900NCE
git status
```

If `git status` says **fatal: not a git repository**, find the folder first with `find ~ -maxdepth 4 -type d -name "Capstone-Project-CAA900NCE"`, then `cd` into the path it prints.

```bash
git checkout main
git pull
cp ~/Downloads/stockwise-final-v10/.github/workflows/deploy.yml .github/workflows/deploy.yml
cp ~/Downloads/stockwise-final-v10/sonar-project.properties .
git add .github/workflows/deploy.yml sonar-project.properties
git commit -m "Add SonarQube Cloud scan to the CI/CD pipeline"
git -c credential.helper= push origin main
git -c credential.helper= push halimat main
```

At the push prompt: **Username** `Halimatcd`. **Password**: your GitHub token (classic, with the **repo** and **workflow** ticks). Skip the `push halimat` line if you scan the team repository instead.

`push origin` deploys from the team repository; `push halimat` runs the scan in Halimat's copy. Look at the **Actions** tab of the repository that has `SONAR_TOKEN` for the scan.

1. GitHub → **Actions** → the run **"Add SonarQube Cloud scan…"**. Wait for the **Test and SonarQube scan** job to turn green (3 to 5 minutes). The **Deploy to Azure** job then redeploys the current version.
2. **Screenshot 1 (successful scan):** open the green job and expand the **SonarQube Cloud scan** step. Capture the end of the log, which shows `ANALYSIS SUCCESSFUL` and a link to the dashboard.
3. Open **https://sonarcloud.io** → your project → **Overview**.
   - **Screenshot 2 (initial results):** the overview showing the counts for **Security** (vulnerabilities), **Reliability** (bugs), **Maintainability** (code smells), **Security Hotspots** and **Coverage**.
   - **Screenshot 3:** the **Issues** tab, filtered to **Type → Vulnerability**. Take another with **Severity → High/Blocker** if any appear.
   - **Screenshot 4:** the **Security Hotspots** tab.
4. **Write down the numbers.** You need them for the report's "Initial scan" table.

---

## Part D. Upload v10: fixes, YOLO and email (both, 20 minutes)

```bash
cd ~/Capstone-Project-CAA900NCE
git pull
cp -R ~/Downloads/stockwise-final-v10/app ~/Downloads/stockwise-final-v10/infra ~/Downloads/stockwise-final-v10/tests ~/Downloads/stockwise-final-v10/docs ~/Downloads/stockwise-final-v10/scripts .
cp ~/Downloads/stockwise-final-v10/.gitignore ~/Downloads/stockwise-final-v10/sonar-project.properties .
cp ~/Downloads/stockwise-final-v10/.github/workflows/deploy.yml .github/workflows/deploy.yml
git rm -r -q --ignore-unmatch scripts/yolo docs/V9-GUIDE.md
```

The last line removes the old laptop YOLO script and the old guide. Messages saying a path did not match are fine.

**Run the tests on your Mac:**

```bash
source .venv/bin/activate
pip install -r app/requirements.txt pytest pytest-cov mongomock
python3 -m pytest
```

You must see **131 passed**. If `.venv` does not exist, run `python3 -m venv .venv` first. If a test fails, stop and send the output.

**Push:**

```bash
git add -A
git commit -m "v10: security fixes, YOLO shelf scan on the website, low-stock email via Azure Monitor"
git -c credential.helper= push origin main
git -c credential.helper= push halimat main
```

GitHub → **Actions** → watch the new run. **Test and SonarQube scan** takes about 4 minutes, and **Deploy to Azure** about 10 minutes. Both must turn green.

> If **Deploy to Azure** says *"Add these GitHub secrets before deploying"*, do Part A, then **Actions → Test, scan and deploy → Run workflow → main**.

---

## Part E. Final scan results (both, 20 minutes)

SonarQube Cloud → project → **Overview**.

1. **Vulnerabilities must be 0.** If any remain, click them and send us a screenshot of the issue page.
2. **Review the Security Hotspots.** A hotspot is code that needs a person to confirm it is safe, so each one needs a decision. Open **Security Hotspots**. For each one, choose **Safe** or **Fixed** and paste the reason. The table below covers the ones we expect:

| Hotspot (what SonarQube says) | Choose | Reason to paste |
|---|---|---|
| CSRF protection (Flask) | Safe | Every form carries a secret CSRF token checked on each POST (`check_csrf` in app.py). The JSON API only accepts `application/json`, which browsers cannot send to another site without CORS permission. Tested in `tests/test_security.py`. |
| Cookie without the "secure" flag | Safe | `SESSION_COOKIE_SECURE` is on whenever the app runs on Azure (HTTPS only). It is off only on a laptop, which uses plain HTTP. |
| Public network access (App Service or Key Vault) | Safe | The web app must be public for customers. Key Vault secrets can be read only by the web app's managed identity (access policy: Get and List). |
| Certificate-based (client certificate) authentication disabled | Safe | Customers are the public and sign in with email and password. Client certificates are not practical for shoppers. |
| Role-based access control disabled on Key Vault | Safe | We use an access policy so that only the web app's identity can read secrets. Our GitHub identity cannot create role assignments, so RBAC would need manual steps. |
| Anything else | — | Send us a screenshot and we will give you the reason. |

3. **Screenshot 5 (final results):** the **Overview** after the review, showing **0 Vulnerabilities** and **0 Security Hotspots to review**.
4. **Screenshot 6:** the **Activity** tab, which shows the first and second analyses (before and after).
5. **Screenshot 7:** the green GitHub Actions run with both jobs.

Code smells (style and maintainability suggestions) may remain. That is allowed; the report explains them.

---

## Part F. Test the live site (both, 15 minutes)

Site: https://stockwise-ebapp-d5amh9exhbe5ebh0.canadacentral-01.azurewebsites.net

If Chrome shows the red warning, use **Microsoft Edge**, or click **Details → visit this unsafe site**. Use a **private window** for the customer.

| Test | Expected result |
|---|---|
| `/api/health` | `"storage": "database"` |
| Sign up as a customer, then reserve **2 × HD webcam** | **My reservations** shows **Waiting for pickup** |
| `/api/health` | `"payments": "stripe-test"` (online deposit is on) |
| Reserve an item | Stripe's payment page opens, showing a **20% deposit** in CAD. Pay with **4242 4242 4242 4242**, any future date, any 3-digit code. You come back to **My reservations** with **Paid $…** |
| Cancel a reservation | Status **Cancelled**, the stock goes back up, and a paid deposit is **refunded** (see Stripe → Transactions) |
| `/owner` as a customer | **"This area is for the store owner"** |
| `/owner/login` as the owner | The dashboard says **Low-stock email alerts: on**, and the top bar shows **Shelf scan** |
| **Shelf scan**: take a phone photo of a desk with a **computer mouse and keyboard**, then upload it | The photo with labelled boxes, and a table: *keyboard 1, mouse 1, Check: … not on this shelf* |
| On the scan result, tick the rows, type a **price** for each **New product**, and click **Update inventory** | The dashboard says *Stock updated …* and *New products added …*. New products appear in **All products** (SKU `YO-…`, category **Scanned items**) and in the shop. Scanning again updates them instead of adding copies. |
| Sell an **In stock** item down to its **Reorder at** number (for example, if 18 are in stock and the reorder level is 6, sell 12) | Within about 10 minutes, `ALERT_EMAIL` gets **"Fired: Sev3 Azure Monitor Alert StockWise low stock"**, with the product name. Check junk mail. |
| Restock the item | Your demo data is back to normal |

**Notes**
- The **first** shelf scan after a deployment takes a few seconds while the model loads; later scans take under a second.
- Azure also sends a one-time **"You've been added to an action group"** email to `ALERT_EMAIL`.
- Each low-stock email can take 5 to 15 minutes, because Azure checks the log every 5 minutes. Show the email you received during rehearsal in the presentation.

---

## Run it on your Mac (optional)

```bash
cd ~/Capstone-Project-CAA900NCE/app
OWNER_EMAIL=owner@example.com OWNER_PASSWORD=local-owner-pass-1 python3 app.py
```

Open http://localhost:5001, and sign in as the owner at http://localhost:5001/owner/login. Press Ctrl+C to stop.

---

## Troubleshooting

| What you see | Fix |
|---|---|
| Scan step: `You are running CI analysis while Automatic Analysis is enabled` | Part B2, step 4: switch Automatic Analysis off, then **Run workflow** again. |
| Scan step: `Not authorized` or `Project not found` | Check `SONAR_TOKEN`, `SONAR_ORGANIZATION` and `SONAR_PROJECT_KEY` (Part B3) against the project's **Information** page. |
| The run summary says "SonarQube scan skipped" | That repository has no `SONAR_TOKEN` secret (Part B3). |
| Repository missing on the SonarQube install screen | SonarQube Cloud was installed on a different GitHub account. Install it on the account that owns the repository (Part B2, step 2), or add the repository under GitHub → Settings → Applications → SonarQube Cloud → Configure. |
| Push: `refusing to allow a Personal Access Token … workflow` | Your token needs the **workflow** tick. Make a new classic token. |
| Push: `rejected … fetch first` | Run `git pull`, then push again. |
| Deploy: `MissingSubscriptionRegistration` | Clement runs this in Cloud Shell: `az provider register --namespace Microsoft.Insights --wait`. Then **Run workflow** again. |
| Site shows **Application Error** after deploying | Wait 3 minutes (the first start installs packages). If it is still there, go to **stockwise-ebapp → Log stream** and send us the last 20 lines. |
| Dashboard says alerts **off** | The `ALERT_EMAIL` secret is empty. Add it (Part A) and run the workflow again. |
| No low-stock email after 20 minutes | Portal → **stockwise-logs → Logs** → run `AppTraces \| where Message startswith "LOW_STOCK"`. If rows appear, check **Monitor → Alerts**. If no rows appear, send us a screenshot. |
| Reserving does not open Stripe | `/api/health` says `"payments": "off"`: add the `STRIPE_SECRET_KEY` secret (Part A) and run the workflow again. |
| Stripe page says the key is invalid | Copy the **Secret key** again from Stripe (Test mode), update the GitHub secret, and run the workflow again. |
| Shelf scan finds nothing | Use a well-lit photo, taken from the front, with the mouse and keyboard clearly visible and not too small. |
