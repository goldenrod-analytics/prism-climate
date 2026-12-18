# Running the FTP egress probe from Azure Container Apps

The FTP-transport decision (requirements §9 #6; probes/findings.md §5) hinges on one question the
workstation run can't answer: **does a passive-mode FTP data connection to PRISM open from inside the
Azure network the app will actually use?** This runbook runs `probe_ftp_standalone.py` as a one-shot
Container Apps *job* to find out. Everything is driven from **Azure Cloud Shell**, so nothing needs
installing locally.

The probe needs only Python's standard library, so it runs in the stock `python:3.13-slim` image
with no build and no packages. The script is handed to the job **inline** (base64) rather than
downloaded from GitHub. That began because the repository was private when this was written, and it
stays because the *only* outbound connection the test then makes is the FTP one we're measuring. The job's execution status
alone tells you the answer (**Succeeded = passive FTP works**, because the script exits 0 only on a
pass).

## Before you start — the one thing that matters

Run this in the **same subscription, resource group, and Container Apps environment the app will
use**. Egress firewalling varies between a default environment and a locked-down one, so a result
from the wrong place doesn't transfer. **Ask the environment owner** for those three names (and whether
an environment already exists to reuse). A fresh environment you create yourself may not match the app's egress.

## Steps

Open Cloud Shell from the Azure portal (the `>_` icon in the top bar) and choose **Bash**.

**First, get the script into Cloud Shell.** In the Cloud Shell toolbar click **Upload/Download files
→ Upload**, and pick `probes/probe_ftp_standalone.py` from your local checkout of this repo. It lands
in your Cloud Shell home directory.

Then paste the blocks below.

```bash
# 1. One-time setup: the Container Apps CLI extension and the resource providers.
az extension add --name containerapp --upgrade
az provider register --namespace Microsoft.App --wait
az provider register --namespace Microsoft.OperationalInsights --wait

# 2. Fill these in from the environment owner, then run the block.
SUBSCRIPTION="<subscription id or name>"
RG="<resource group>"
ENVIRONMENT="<existing Container Apps environment name>"   # reuse the app's, don't invent one
JOB="prism-ftp-probe"

az account set --subscription "$SUBSCRIPTION"

# 2b. ONLY if there is genuinely no environment to reuse (note the egress caveat above):
# LOCATION="<region, e.g. westus2>"
# az containerapp env create --name "$ENVIRONMENT" --resource-group "$RG" --location "$LOCATION"

# 3. Encode the uploaded script into a single string to hand the container.
B64=$(base64 -w0 probe_ftp_standalone.py)

# 4. Create the job: stock python image, manual trigger, NO retries (retrying FTP is against the
#    fetch discipline), decode the inlined script and run it. The decode code has no quote
#    characters on purpose (the base64 rides in as a separate arg), so nothing fights the shell.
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
  --args "-c" "import base64,sys; exec(base64.b64decode(sys.argv[1]).decode())" "$B64"

# 5. Run it.
az containerapp job start --name "$JOB" --resource-group "$RG"

# 6. Check the result. Re-run this until Status is Succeeded or Failed (takes ~1 minute):
az containerapp job execution list --name "$JOB" --resource-group "$RG" \
  --query "[].{name:name, status:properties.status, start:properties.startTime}" -o table
```

- **Status `Succeeded`** → the exit code was 0 → **passive-mode FTP works from this environment.**
- **Status `Failed`** → the probe exited non-zero → passive FTP is blocked (or a grid transfer
  didn't complete). Read the log to see which line failed.

```bash
# 7. Read the printed VERDICT and the PASS/FAIL lines. Replace EXECUTION with a name from step 6.
az containerapp job logs show \
  --name "$JOB" --resource-group "$RG" \
  --execution EXECUTION --container "$JOB" --follow false
```

If step 7 errors with a container-name mismatch, open the job in the portal → **Execution history**
→ the execution → **Console/Logs**; the same output is there.

```bash
# 8. Clean up when you're done.
az containerapp job delete --name "$JOB" --resource-group "$RG" --yes
```

## Reading the outcome

The log ends in one line:

- `VERDICT: PASS - passive-mode FTP works here ...` → FTP transport is viable in this environment,
  and the FTP proposal (the requirements §5–§6 rewrite) can proceed.
- `VERDICT: FAIL - passive-mode FTP egress is blocked from here.` → the firewall blocks it; the
  library stays on the current HTTP download-and-cache architecture. That is a real answer, not a
  setback — it's exactly what the probe exists to find out.

The four `PASS/FAIL (n)` lines above the verdict show which step drew the line — (1) login,
(2) the passive data connection (the egress-critical one), (3) a real grid transfer, (4) reusing one
connection for many RETRs. A `size_match=False` on (3) is not a failure — it just means the grid was
re-released since the workstation run.

Copy the verdict line and those four lines into probes/findings.md §5 as the dated ACA result, then
update requirements §9 #6.

## Notes

- The base64 arg is ~7 KB; that's well within a command-line argument's size. If a future, larger
  probe ever pushes past it, upload the script and mount it instead of inlining.
- `--replica-retry-limit 0` is deliberate: the fetch discipline says never retry into an FTP failure.
  Leave it at 0 so a blocked connection reports once, cleanly.
