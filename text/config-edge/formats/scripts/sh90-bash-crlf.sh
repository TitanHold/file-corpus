#!/usr/bin/env bash
# Bash edge cases
set -euo pipefail
readonly IMAGE="${1:-disk.img}"
declare -a parts=(STATE "KERN-A" 'ROOT A')
printf '%s\n' "${parts[@]}"
tab=$'a\tb'
cat <<'EOF'
literal $IMAGE
EOF
cat <<-EOF
	expanded ${IMAGE}
	EOF
if [[ -f "$IMAGE" ]]; then
  echo "found"
fi
