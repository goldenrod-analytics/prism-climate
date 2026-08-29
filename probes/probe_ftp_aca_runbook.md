# Running the FTP egress probe from Azure Container Apps

The FTP-transport decision (requirements §9 #6; probes/findings.md §5) hinges on one question the
workstation run can't answer: **does a passive-mode FTP data connection to PRISM open from inside the
Azure network the app will actually use?** This runbook runs `probe_ftp_standalone.py` as a one-shot
Container Apps *job* to find out. Everything is driven from **Azure Cloud Shell**, so nothing needs
installing locally.

The probe needs only Python's standard library, so it runs in the stock `python:3.13-slim` image
with no build and no packages. The job command fetches the script over HTTPS and runs it; the job's
execution status alone tells you the answer (**Succeeded = passive FTP works**, because the script
exits 0 only on a pass).

## Before you start — the one thing that matters

Run this in the **same subscription, resource group, and Container Apps environment the app will
use**. Egress firewalling varies between a default environment and a locked-down one, so a result
from the wrong place doesn't transfer. **Ask Tim** for those three names (and whether an environment
already exists to reuse). A fresh environment you create yourself may not match the app's egress.

## Steps (paste into Cloud Shell → Bash)

Open Cloud Shell from the Azure portal (the `>_` icon in the top bar) and choose **Bash**.

```bash
# 1. One-time setup: the Container Apps CLI extension and the resource providers.
az extension add --name containerapp --upgrade
az provider register --namespace Microsoft.App --wait
az provider register --namespace Microsoft.OperationalInsights --wait

# 2. Fill these in from Tim, then run the block.
SUBSCRIPTION="<subscription id or name>"
RG="<resource group>"
ENVIRONMENT="<existing Container Apps environment name>"   # reuse the app's, don't invent one
JOB="prism-ftp-probe"
RAW_URL="https://raw.githubusercontent.com/goldenrod-analytics/prism-climate/docs/requirements-review/probes/probe_ftp_standalone.py"

az account set --subscription "$SUBSCRIPTION"

# 2b. ONLY if there is genuinely no environment to reuse (note the egress caveat above):
# LOCATION="<region, e.g. westus2>"
# az containerapp env create --name "$ENVIRONMENT" --resource-group "$RG" --location "$LOCATION"

# 3. Create the job: stock python image, manual trigger, NO retries (retrying FTP is against the
#    fetch discipline), fetch the standalone probe and run it. The code arg has no quote characters
#    on purpose (the URL rides in as a separate arg), so nothing in it fights the shell.
az containerapp job create \
  --name "$JOB" \
  --resource-group "$RG" \
  --environment "$ENVIRONMENT" \
  --trigger-type Manual \
  --replica-timeout 600 \
  --replica-retry-limit 0 \
  --replica-completion-count 1 \
  --parallelism 1 \
  --cpu 0.25 --memory 0.5Gi \
  --image python:3.13-slim \
  --command python \
  --args "-c" "import urllib.request,sys; exec(urllib.request.urlopen(sys.argv[1]).read().decode())" "$RAW_URL"

# 4. Run it.
az containerapp job start --name "$JOB" --resource-group "$RG"

# 5. Check the result. Re-run this until Status is Succeeded or Failed (takes ~1 minute):
az containerapp job execution list --name "$JOB" --resource-group "$RG" \
  --query "[].{name:name, status:properties.status, start:properties.startTime}" -o table
```

- **Status `Succeeded`** → the exit code was 0 → **passive-mode FTP works from this environment.**
- **Status `Failed`** → the probe exited non-zero (egress blocked) *or* the container couldn't fetch
  the script. Read the log to tell which — see below.

```bash
# 6. Read the printed VERDICT and the PASS/FAIL lines. Replace EXECUTION with a name from step 5.
az containerapp job logs show \
  --name "$JOB" --resource-group "$RG" \
  --execution EXECUTION --container "$JOB" --follow false
```

If step 6 errors with a container-name mismatch, open the job in the portal → **Execution history**
→ the execution → **Console/Logs**; the same output is there.

```bash
# 7. Clean up when you're done.
az containerapp job delete --name "$JOB" --resource-group "$RG" --yes
```

## Reading the outcome

The log ends in one line:

- `VERDICT: PASS - passive-mode FTP works here ...` → FTP transport is viable in this environment.
  The FTP proposal (requirements §5–§6 rewrite) can proceed.
- `VERDICT: FAIL - passive-mode FTP egress is blocked from here.` → the firewall blocks it; the
  library stays on the current HTTP download-and-cache architecture. That is a real answer, not a
  setback — it's exactly what the probe exists to find out.

Copy the verdict line (and the four PASS/FAIL lines above it) into probes/findings.md §5 as the
dated ACA result, then update requirements §9 #6.

## If the fetch itself is blocked (Plan B)

If the log shows a `urllib`/HTTPS error rather than an FTP result, this environment blocks outbound
HTTPS to GitHub — a separate egress finding. To test FTP without any GitHub call, inline the script
instead: in Cloud Shell, recreate `probe_ftp_standalone.py` (paste its contents), then

```bash
B64=$(base64 -w0 probe_ftp_standalone.py)
# recreate the job with these two lines swapped in for --command/--args in step 3:
#   --command python \
#   --args "-c" "import base64,os; exec(base64.b64decode(os.environ['S']).decode())" \
#   --env-vars "S=$B64"
```

Now the only outbound connection the test makes is the FTP one we're measuring.

## Note

The `RAW_URL` points at the `docs/requirements-review` branch. After PR #1 merges, change that branch
segment to `main` (or delete-and-recreate the job with the updated URL).
