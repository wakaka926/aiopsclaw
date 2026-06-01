#!/usr/bin/env bash
set -u

ENDPOINT="${ENDPOINT:-http://localhost:8683/searchapi/3.0.0/semantic/search}"
COMPOSE_DIR="${COMPOSE_DIR:-/node1/projects/eureka/release_env/patent_solr}"
LOG_FILE="${LOG_FILE:-/var/log/semantic-search-monitor.log}"
CURL_CONNECT_TIMEOUT="${CURL_CONNECT_TIMEOUT:-10}"
CURL_MAX_TIME="${CURL_MAX_TIME:-120}"

log() {
  local message="$1"
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$message" | tee -a "$LOG_FILE"
}

restart_compose() {
  log "semantic search check failed; restarting docker-compose in $COMPOSE_DIR"

  if [ ! -d "$COMPOSE_DIR" ]; then
    log "restart skipped: compose directory does not exist: $COMPOSE_DIR"
    return 1
  fi

  if command -v docker-compose >/dev/null 2>&1; then
    (cd "$COMPOSE_DIR" && docker-compose restart)
  else
    (cd "$COMPOSE_DIR" && docker compose restart)
  fi
}

main() {
  local response_file
  local status
  local curl_exit

  response_file="$(mktemp)"

  status="$(
    curl --silent --show-error \
      --location --request POST "$ENDPOINT" \
      --header 'Content-Type: application/json' \
      --connect-timeout "$CURL_CONNECT_TIMEOUT" \
      --max-time "$CURL_MAX_TIME" \
      --output "$response_file" \
      --write-out '%{http_code}' \
      --data @- <<'JSON'
{
  "q": "TTL_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^2 OR TTL_MT_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^2 OR TTL_CN_WORDS:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^2 OR ABST_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^5 OR ABST_MT_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^5 OR ABST_CN_WORDS:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^5 OR CLMS_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^10 OR CLMS_MT_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^12 OR CLMS_CN_WORDS:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^12 OR DESC_CN:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^10 OR DESC_CN_WORDS:(平台 OR 透视 OR 空间 OR 透视玻璃 OR 防眩光 OR 玻璃 OR 眩光 OR 框架 OR 防眩 OR 汽车 OR 黑板 OR 智能 OR 智能汽车 OR 黑色)^10 OR ICL_FACET:(G06N3/04 OR B43L1/04 OR G06F3/041 OR G09B5/06 OR B43L1/10 OR C03C15/00 OR C03C17/00)^20 OR CPC_FACET:(G06F3/045 OR G06F3/042 OR B43L1/04 OR A47B97/04 OR C03C17/007 OR G06F3/044 OR B43L21/02 OR F21S8/00)^20 OR CITE_IPC_FACET:(G06N3/04 OR B43L1/04 OR G06F3/041 OR G09B5/06 OR B43L1/10 OR C03C15/00 OR C03C17/00)^10 OR CITE_CPC_FACET:(G06F3/045 OR G06F3/042 OR B43L1/04 OR A47B97/04 OR C03C17/007 OR G06F3/044 OR B43L21/02 OR F21S8/00)^10",
  "fqs": [
    "DOCUMENT_TYPE:(CN)",
    "SIMPLE_LEGAL_STATUS:(1 OR 2)",
    "IS_SEMANTIC_CN:TRUE",
    "IPC_SUB_CLASS:(B43L OR B60J OR B60Q OR B60R OR B32B OR B60H OR B60K OR C03C OR G02B OR G05B) OR IPC_MAIN_GROUP:(B43L1 OR G06F3 OR G09B5 OR C03C15 OR C03C17 OR F16M11 OR F16M13) OR CPC_SUB_CLASS:(B43L OR B60J OR B60Q OR B60R OR B32B OR B60H OR B60K OR C03C OR G02B OR G05B) OR CPC_MAIN_GROUP:(G06F3)"
  ],
  "fls": [
    "_id",
    "score",
    "PDOCID"
  ],
  "search_milvus": true,
  "milvus_params": {
    "topk": 50000,
    "nprobe": 120,
    "mode": "vector",
    "text_vector": "R7L/vaUrXT2xMZI9jyj/vV/joL0fofE9SAaSPFYurj21kAI+DIA0Pj7TUD73NKc+JvzsvWqf8L3FmSw+F2uTvIVEBb3PPoi8Mzt6PrfpAz3+nMQ9WjE3vqrrgzyxYQk8anKevYED3j2U4wG9b7VDPHOgor3icZ++wv3kPOlYSb7gPcC9z+hOPWtSFT5r+SY9GMyQPQNdEr1NhhY+VFTnvQGAbL5+FzE+/ebtvCmbC73Lk9094g2LPYZVIb2C1w89pz6/vY4lzLz5UxK+2cShPQyNlb2kDD4926buvRz9mz4mSE89tfsHvMe5fD4ZH1I9r83pOVIys7xiPHq9azwFPg==",
    "cpc_vector": "jOW2PqMtUj9z8hu/ppMQPYL2Ab9QkX+83iIQv41gqr6SdrG97I9TP70bIb4wTw4+AL56Pq6St75KAJK+Matjv+Nppb08i2e/W7MyP4e+Tr982Da/8MdUv7QyJT9HzRG/zbcOvibWfr4NGzS+Fxnpvoyvfb1yuiG/fM8ev/HwOT4Cktg9bAVFPU+Xib/Q7TQ9g3GLPg7co78DoL0+5iMuvgoRzr7Zbpa/crEmPoo+8b4Kdvu9TG4SPlQL6z0ySZE+ImWgvtJdRL+wGEQ+mME7vWyhKb+ETpQ+rJ2DPcb/Ib4sYJ6/DwSzvijrPT1G8/E+hNsZPpbyIj+9jbM/FAqKvzRw3T72eBU/1GcFPzRxPr9E++G+unMUvpsG877X4u++SoC0PUDDWb/Iej8/7jOSP0FBDb/aYJG+kf7uPqe5qj4IfN0+mCbAPSCEBT+ZxwI//nQ7P7kHR7+LHrK+V6Y6P5iuKD6GFCg/et1KPlRcDr6uS0e/VJ9APjrnkz8BAzW/dAiIvmh86j06rN0+TRfBPizK7r2u/+a9ivUBv9NUUL6kMSi/ZDHSvVMR4L6qHRY9meauP1rjgT0lTWk/DEmqP6xgNz+n3rG+Ok6rvlA3/D1kswS/jPuVvwDGOr+NsY0+GKAaP4wwuD2omH89zM8sv7zlGb6utEq+W/gIv7TsaT/SPNu9riSSPjfoJD7FWjU/0tB+PoJSOj89bDo+1lgEP98557+wjeE+5M7IPoKZQ794ZgG/D9KMPogMBT9cXZK+v5dAP3Wo/z5d8q4/bumKPrL8gT8kILY+2ob9PbVdvT9J6aY+WleFPn2ukr72lb2+uDoJPrJOjL8AhYu9rtCyPskNgr6fkDG+VqQbvweZpr7wvRe/ePCgvus4Hb/uE6S9twcjv2YjK78PKZw+X2+MviDtRjwj9cS9Pui8vYAl7b1untk/gHemPonrDT9aiSA/UfoQv0R6J75nWRi+CCe3PpJv4r4eCaU+LMkHP9CPUr80IL89yIoJPytdHT4E684+2jMAP7SAVz1WAR6/Ca4EvwnWcT4ixl2/bu9vvvFdlL52iCc+22zRPmccpz4WPOa+U6Z1PzImFb2E0li+QMJXvFzxq76YBY+/g4JzvfbzvD+PmZa+r7lnv6F68j72Vqe9eSv9PpqNLr843ge+LztXv870wz41MsM+Ib4Pv3tdpr6bDWe/Tj7XPIZfzb4OM8E+WHzAvCCjhj37gJO/T25Iv/cooD4m1ne9xSCGvqUxor5dZ6c+ZpEQvi4vLr9GnsI+aj+zP14VyT5KlJO+yG42vmv6Or+Clyk/wMkaPLoYAL6nZ9y+DkBfPyixdz6x2s6+ydv3PtSO6756G4a/hYTDPg=="
  },
  "start": 0,
  "rows": 2000,
  "sort": [
    {
      "field": "score",
      "order": "desc"
    }
  ],
  "timeout": 90000,
  "qt": "/EN_CN",
  "extra_params": {
    "use_default_sim": true
  }
}
JSON
  )"
  curl_exit=$?

  if [ "$curl_exit" -ne 0 ]; then
    log "curl failed with exit code $curl_exit"
    restart_compose
    rm -f "$response_file"
    exit 1
  fi

  if [ "$status" != "200" ]; then
    log "unexpected HTTP status: $status; response saved in $response_file"
    restart_compose
    exit 1
  fi

  log "semantic search check passed with HTTP 200"
  rm -f "$response_file"
}

main "$@"
