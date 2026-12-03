# Shared settings for the GCP scripts. Edit PROJECT_ID, keep the rest unless you have a reason.
export PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
# Make every gcloud command in the scripts that source this file use PROJECT_ID, not whatever project gcloud
# happens to default to: 06_workload_identity.sh once looked for the cluster in another project of the same account.
if [ -n "$PROJECT_ID" ]; then export CLOUDSDK_CORE_PROJECT="$PROJECT_ID"; fi
export REGION="${REGION:-australia-southeast1}"
export ZONE="${ZONE:-australia-southeast1-a}"
export CLUSTER="${CLUSTER:-smartpark}"
# 4 vCPU / 16 GiB -> 3 API pods per node (3167m usable after kube-system takes 753m).
#
# e2 over the alternatives on measured cost, and the measurement cuts both ways. Every
# 4-vCPU/16-GiB machine the zone offers was priced from the Cloud Billing API in AUD:
# e2-standard-4 is the cheapest per hour at 0.2644, ahead of n4 (+19%), n2d/t2d (+26%),
# c3 (+33%), c2d (+36%) and n2 (+45%). Per *image* the ranking reverses - one core does
# 154.5 ms on n4-standard-4 against 349.5 ms on e2, so n4 is 47% cheaper per thousand
# images. That only matters when the CPU is the bottleneck. When e2 was chosen it was not:
# the load generator capped at ~30 req/s, which one pod absorbed at zero shedding, and over
# the 24.7 node-hours used up to then n4 would have cost 20% MORE (AUD 8.02 against 6.66).
# The later in-cluster benchmarks had pods at their CPU limit, so the case for n4 is now
# stronger and untested (docs/DECISIONS.md, machine type).
export MACHINE_TYPE="${MACHINE_TYPE:-e2-standard-4}"
# The boot disk is read once at node start (the init container then pulls assets over the
# network), so IOPS are irrelevant and the cheapest class wins: 0.0751 AUD/GiB-month
# against 0.1877 for balanced. Note n4-class machines do not support pd-standard.
export DISK_TYPE="${DISK_TYPE:-pd-standard}"
export MAX_NODES="${MAX_NODES:-3}"
export REPO="${REPO:-smartpark}"
export IMAGE_NAME="${IMAGE_NAME:-smartpark-api}"
export TAG="${TAG:-v1}"
export ASSETS_BUCKET="${ASSETS_BUCKET:-${PROJECT_ID}-smartpark-assets}"
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:${TAG}"
