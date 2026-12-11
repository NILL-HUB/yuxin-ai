#!/usr/bin/env bash
# 生产同步：把本地代码差异同步到生产服务器（**剔除不该上生产的文件**）。
#
# ## 为什么要脚本化（2026-12-03 用户要求）
#
# 「你同步的时候应该把不该放到生产的文件剔除掉，例如 tmp 临时目录以及测试文件，
# 减少体积，这些东西放上去也没用」
#
# 手工 `tar -T 文件列表` 只覆盖"差异文件"，历史遗留的 `api/test`、`ui/tmp`、
# 构建产物从未清理过——生产 `api/test` 有 9.1M、`ui/tmp` 1.4M 的调试脚本残留。
# 本脚本把「同步什么」与「删什么」都写成显式规则。
#
# ## 用法
#
#   bash scripts/sync_prod.sh            # 只同步代码（增量，幂等）
#   bash scripts/sync_prod.sh --restart  # 同步后重启 api/celery
#
# ## 排除规则（**单一权威**，勿在别处再写一套）
#
# 生产只需要「运行时能跑的东西」。以下一律不同步、并在同步时从生产删除：
#   - 测试：api/test、desktop/test、ui/src/**/__tests__、*.spec.ts、*.test.js
#   - 临时：api/tmp、ui/tmp、tmp/、*.tmp、api/scripts/_tmp_*.py
#   - 构建产物：desktop/dist、desktop/dist-nsis、mobile/dist（生产用预构建包，不从源码构建）
#   - 工具链：desktop/node_modules、*/__pycache__
#
# 例外（**故意保留**）：
#   - api/internal/core/unstructured/nltk_data：NLTK 运行期数据（58M），删了 PDF 分词就废
#   - desktop-updates：桌面端安装包分发目录（1.3G），生产的核心用途
#
# ## 为什么不用 rsync
#
# 本机是 Windows（无 rsync 客户端）；生产有 rsync 但方向相反。故用
# 「tar 打包差异 → scp → 生产解包 → 按排除清单 rm」四步，幂等可重跑。

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/id_ed25519}"
PROD_HOST="${PROD_HOST:-ubuntu@203.195.197.34}"
PROD_DIR="${PROD_DIR:-~/openagent}"
WORK="$REPO_ROOT/.sync"
DO_RESTART=0
ALLOW_DIRTY=0
for arg in "$@"; do
  case "$arg" in
    --restart) DO_RESTART=1 ;;
    --allow-dirty) ALLOW_DIRTY=1 ;;
  esac
done

# 生产上必须删除的路径（相对 PROD_DIR）——与文件头的排除规则同源。
PROD_PURGE_PATHS=(
  "api/test"
  "api/tmp"
  "ui/tmp"
  "tmp"
  "desktop/test"
  "desktop/dist"
  "desktop/dist-nsis"
  "desktop/dist-verify"
  "mobile/dist"
  "api/scripts/pyinstaller/build"
)

# ── 防呆守卫：工作区有未提交改动时拒绝同步（2026-12-12 事故） ───────────────
# 本脚本会把「未跟踪的新文件」一并同步（新文件必须这样才上得去），因此
# 半成品代码同样会被推上生产：2026-12-11 一次同步把未提交的账号功能代码
# （含未执行的新迁移）推到了生产 → 线上跑新代码、DB 缺列，用户直接报错。
# 规则：必须先把改动提交完整（且迁移已在生产执行）再同步。
if [[ "$ALLOW_DIRTY" != "1" ]]; then
  # core.quotepath=false：中文文件名不转义，过滤规则才能命中
  dirty="$(git -C "$REPO_ROOT" -c core.quotepath=false status --porcelain     | grep -vE '^\?\? (tmp-public-apps\.json|火山方舟|desktop/dist-dev-test)' || true)"
  if [[ -n "$dirty" ]]; then
    echo "✗ 工作区有未提交改动，拒绝同步（避免半成品上生产）："
    echo "$dirty" | sed 's/^/    /'
    echo "  请先提交（git add -A && git commit），或显式 --allow-dirty 跳过本守卫。"
    exit 1
  fi
fi

mkdir -p "$WORK"

echo "==> 1/5 计算差异文件（md5 对比，排除规则内文件不参与）"
# 本地受影响文件：git 已跟踪 + 未跟踪但非忽略（排除清单本身也会被下面的 grep 过滤）
{
  git -C "$REPO_ROOT" ls-files
  git -C "$REPO_ROOT" ls-files --others --exclude-standard
} | grep -E '^(api|ui|desktop|mobile|docker)/' \
  | grep -vE '(^api/test/|^desktop/test/|^ui/tmp/|^api/tmp/|__tests__/|\.spec\.ts$|\.test\.js$|/__pycache__/|^desktop/dist|^mobile/dist)' \
  | sort -u > "$WORK/tracked.txt"

echo "    候选文件 $(wc -l < "$WORK/tracked.txt")"

echo "==> 2/5 拉取生产端 md5（同一批文件）"
while IFS= read -r f; do printf '%s\n' "$f"; done < "$WORK/tracked.txt" \
  | sed 's|^api/||' > "$WORK/tracked_prod_rel.txt"

# 一次性取生产全量 md5（比逐文件 ssh 快两个数量级）
# **不做扩展名过滤**：生产需要的不只是代码，还包括运行期资源
# （nltk_data 的 bcmap/pickle/tab、PDF 字体 pfb、图标 svg/png、i18n 的 md）。
# 体积由「排除目录」控制（test/tmp/dist/node_modules/__pycache__），
# 不靠扩展名裁剪——早期用白名单过滤导致资源文件每次判为需同步，白传 58M。
"$REPO_ROOT/tmp/rssh.sh" "cd $PROD_DIR && find api ui desktop mobile docker -type f \
  -not -path '*/__pycache__/*' -not -path '*/node_modules/*' \
  -not -path 'api/test/*' -not -path 'desktop/test/*' -not -path 'ui/tmp/*' \
  -not -path 'api/tmp/*' -not -path 'desktop/dist*' -not -path 'mobile/dist/*' \
  | xargs md5sum 2>/dev/null | sed 's|^\([a-f0-9]*\)  |\1 |'" \
  | tr -d '\r' > "$WORK/prod.md5"

echo "==> 3/5 逐文件比对，产出待同步清单"
python - "$WORK" <<'PY'
import hashlib, os, sys

work = sys.argv[1]
repo = os.path.dirname(work)

def load(path):
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                parts = line.split(" ", 1)
                if len(parts) == 2:
                    out[parts[1].strip()] = parts[0]
    except FileNotFoundError:
        pass
    return out

prod = load(os.path.join(work, "prod.md5"))
todo = []
with open(os.path.join(work, "tracked.txt"), encoding="utf-8") as fh:
    for raw in fh:
        rel = raw.strip()
        if not rel:
            continue
        abs_path = os.path.join(repo, rel)
        if not os.path.isfile(abs_path):
            continue  # 本地已删除：由生产清理阶段处理，不在此处下发
        # 用 hashlib 而不是调 md5sum：Git Bash 经 subprocess 调用时，MSYS 的
        # 路径转换会在输出里插入 `\`（实测 `e3135...`），导致与生产端哈希
        # 永远不相等 → 每次全量重传。hashlib 无外部进程、无平台差异。
        try:
            with open(abs_path, "rb") as fh:
                local_hash = hashlib.md5(fh.read()).hexdigest()
        except OSError:
            continue
        if prod.get(rel) != local_hash:
            todo.append(rel)

with open(os.path.join(work, "todo.txt"), "w", encoding="utf-8", newline="\n") as fh:
    fh.write("\n".join(todo) + ("\n" if todo else ""))

print(f"    需同步 {len(todo)} 个文件")
PY

if [[ ! -s "$WORK/todo.txt" ]]; then
  echo "    无文件需要同步"
else
  echo "==> 4/5 打包上传解包"
  tar czf "$WORK/sync.tgz" -T "$WORK/todo.txt"
  scp -q -o ConnectTimeout=25 -i "$SSH_KEY" -o StrictHostKeyChecking=no \
    "$WORK/sync.tgz" "$PROD_HOST:~/sync.tgz"
  "$REPO_ROOT/tmp/rssh.sh" "cd $PROD_DIR && tar xzf ~/sync.tgz && echo '    extracted'"
fi

echo "==> 5/5 清理生产端不该存在的文件"
purge_cmd="cd $PROD_DIR"
for p in "${PROD_PURGE_PATHS[@]}"; do
  purge_cmd="$purge_cmd && rm -rf '$p'"
done
purge_cmd="$purge_cmd && find . -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null; echo '    purged'"
"$REPO_ROOT/tmp/rssh.sh" "$purge_cmd"

if [[ "$DO_RESTART" == "1" ]]; then
  echo "==> 重启生产服务"
  "$REPO_ROOT/tmp/rssh.sh" "sudo docker restart llmops-api llmops-celery llmops-celery-memory >/dev/null 2>&1 && echo '    restarted'"
fi

echo "完成。"
echo "提醒：若本次包含 api/internal/migration/ 新迁移，必须在生产执行："
echo "  sudo docker exec llmops-api sh -c 'cd /app/api && PYTHONPATH=/app/api alembic -c internal/migration/alembic.ini upgrade head'"
