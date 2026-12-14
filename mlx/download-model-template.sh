#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# mlx/download-model-template.sh — TEMPLATE pre všetky budúce download skripty.
#
# Kopíruj na mlx/download-<short-name>.sh, vyplň CONFIG blok a hlavičku,
# odstráň nepoužité OPTIONAL bloky, potom chmod +x a spusti (spúšťa
# používateľ). SEM NEPRIDÁVAJ tvorbu manifestu — ten je samostatný krok
# (create-model-install-manifest.py) po nezávislom overení checkpointu.
#
# Model:    <org>/<model-id> — one-line účel / kvantizácia / runtime poznámka
# Revision: <40-hex> (pin z https://huggingface.co/api/models/<org>/<id> → "sha")
# Layout:   <N> core shards + index + <tokenizer/config súbory> + <extra súbory>
#           Hub usedStorage ~<X> GB. hf download overuje LFS sha256 voči
#           pinutej revízii; post-checky dole len tvrdovo overujú layout.
# Nahradz:  <žiadny / <org>/<stary-id> — mazanie starého checkpointu je
#           VŽDY samostatná schválená úloha, nikdy nie v tomto skripte.
# =============================================================================

# --- CONFIG (pri každom novom modeli prepis) ---------------------------------
MODEL_ID="<org>/<model-id>"
REVISION="<40-hex-commit-sha>"
DEST="$HOME/models/hf/<short-dir-name>"
REGISTRY_ORG="<org>"
LINK_NAME="<repo-dir-name>"      # symlink: registered/<org>/<repo-dir-name>
EXPECTED_CORE_SHARDS="<N>"
REQUIRED_FILES=(
    config.json
    tokenizer.json
    model.safetensors.index.json
    # pridaj podľa tree repozitára, napr.:
    # chat_template.jinja
    # generation_config.json
    # preprocessor_config.json        (vision modely)
    # drafter/config.json             (MTP/external drafter pack)
    # drafter/model.safetensors
)
# --- KONIEC CONFIG ------------------------------------------------------------

if [[ "$MODEL_ID" == *"<"* || "$REVISION" == *"<"* || "$EXPECTED_CORE_SHARDS" == *"<"* ]]; then
    printf 'Template nie je vyplneny — uprav CONFIG blok pred spustenim.\n' >&2
    exit 1
fi

REGISTRY="$HOME/models/hf/registered/$REGISTRY_ORG"
mkdir -p "$DEST" "$REGISTRY"

# Xet CAS zlyhal pri rekonštrukcii veľkých shardov v minulosti na tomto
# hosti; štandardný Hub HTTP spoľahlivo nadväzuje na partial súbory.
# Jeden worker sa vyhýba dočasným lokálnym DNS zlyhaniam pri súbežných
# veľkých shardochoch — každý retry pokračuje v DEST.
for attempt in {1..5}; do
    if HF_HUB_DISABLE_XET=1 /opt/homebrew/bin/uvx --from huggingface_hub hf download "$MODEL_ID" \
        --revision "$REVISION" --local-dir "$DEST" --max-workers 1; then
        break
    fi
    if [[ "$attempt" -eq 5 ]]; then
        exit 1
    fi
    printf 'Hub download failed; retrying in %s seconds (%s/5).\n' "$((attempt * 30))" "$attempt" >&2
    sleep "$((attempt * 30))"
done

# Post-download verifikácia: povinné súbory + počet core shardov.
for f in "${REQUIRED_FILES[@]}"; do
    if [[ ! -s "$DEST/$f" ]]; then
        printf 'Missing or empty: %s\n' "$DEST/$f" >&2
        exit 1
    fi
done
shard_count="$(find "$DEST" -maxdepth 1 -name 'model-0*.safetensors' | wc -l | tr -d ' ')"
if [[ "$shard_count" -ne "$EXPECTED_CORE_SHARDS" ]]; then
    printf 'Core shard count %s != expected %s\n' "$shard_count" "$EXPECTED_CORE_SHARDS" >&2
    exit 1
fi

# OPTIONAL: presné byte veľkosti — odkomentuj a vyplň z hf API tree
# (https://huggingface.co/api/models/<org>/<id>/tree/<revision>?recursive=true):
# [[ "$(stat -f %z "$DEST/<subor>")" -eq <bytes> ]]

# OPTIONAL: sha256 pre súbory klonované/kopírované z iného packu — lfs.oid z
# hf API tree, over po kópii a pri mismatch re-fetch z Hubu:
# [[ "$(shasum -a 256 "$DEST/<subor>" | cut -d' ' -f1)" == "<sha256>" ]]

# OPTIONAL: exclude súbory, ktoré sa klonujú z iného packu — prid do downloadu:
# --exclude "<subor>"

# Registrácia: stabilný symlink do registry stromu gatewaya.
LINK="$REGISTRY/$LINK_NAME"
if [[ -e "$LINK" || -L "$LINK" ]]; then
    [[ "$(realpath "$LINK")" == "$DEST" ]]
else
    ln -s "$DEST" "$LINK"
fi

printf '%s download complete: %s\n' "$MODEL_ID" "$REVISION"
printf 'Next (agent): create-model-install-manifest.py --root "%s" --hf-id "%s" --revision "%s"\n' "$DEST" "$MODEL_ID" "$REVISION"
