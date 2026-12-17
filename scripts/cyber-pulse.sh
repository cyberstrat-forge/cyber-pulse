#!/usr/bin/env bash
#
# cyber-pulse.sh - Cyber Pulse 统一管理入口
#
# 功能:
#   - deploy:      部署服务（检查依赖 + 生成配置 + 启动服务）
#   - start:       启动服务
#   - stop:        停止服务
#   - restart:     重启服务
#   - status:      查看服务状态
#   - logs:        查看日志
#   - config:      配置管理
#   - check-update: 检查更新
#   - upgrade:     升级系统（自动快照 + 失败回滚）
#   - snapshot:    快照管理
#

set -euo pipefail

# ============================================
# 全局配置
# ============================================

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m' # No Color

# 获取项目根目录
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DEPLOY_DIR="$PROJECT_ROOT/deploy"
COMPOSE_FILE="$DEPLOY_DIR/docker-compose.yml"
ENV_FILE="$DEPLOY_DIR/.env"
UPGRADE_DIR="$DEPLOY_DIR/upgrade"
SNAPSHOTS_DIR="$PROJECT_ROOT/.snapshots"
BACKUP_DIR="$DEPLOY_DIR/backup"
BACKUPS_DIR="$PROJECT_ROOT/backups"

# 环境配置
CURRENT_ENV="${CYBER_PULSE_ENV:-}"
ENV_OVERRIDE_FILE="$PROJECT_ROOT/.cyber-pulse-env"
COMPOSE_ENV_FILE=""

# Docker Compose 命令
if docker compose version &>/dev/null; then
    DOCKER_COMPOSE="docker compose"
else
    DOCKER_COMPOSE="docker-compose"
fi

# ============================================
# 工具函数
# ============================================

print_banner() {
    echo -e "${CYAN}"
    echo "╔══════════════════════════════════════════════════════════════╗"
    echo "║   ██████╗██╗   ██╗██████╗ ███████╗██████╗                   ║"
    echo "║  ██╔════╝╚██╗ ██╔╝██╔══██╗██╔════╝██╔══██╗                  ║"
    echo "║  ██║      ╚████╔╝ ██████╔╝█████╗  ██████╔╝                  ║"
    echo "║  ██║       ╚██╔╝  ██╔══██╗██╔══╝  ██╔══██╗                  ║"
    echo "║  ╚██████╗   ██║   ██████╔╝███████╗██║  ██║                  ║"
    echo "║   ╚═════╝   ╚═╝   ╚═════╝ ╚══════╝╚═╝  ╚═╝                  ║"
    echo "║                                                              ║"
    echo "║        Cyber Pulse - 战略情报采集系统                        ║"
    echo "╚══════════════════════════════════════════════════════════════╝"
    echo -e "${NC}"
}

print_header() {
    echo -e "\n${BLUE}═══════════════════════════════════════════════════════════════${NC}"
    echo -e "${BOLD}$1${NC}"
    echo -e "${BLUE}═══════════════════════════════════════════════════════════════${NC}\n"
}

print_step() {
    echo -e "\n${CYAN}[→]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[✓]${NC} $1"
}

print_error() {
    echo -e "${RED}[✗]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[!]${NC} $1"
}

die() {
    print_error "$1"
    exit 1
}

# ============================================
# 模式检测函数
# ============================================

# 检测是否为 git 仓库（支持 worktree）
is_git_repo() {
    [[ -d "$PROJECT_ROOT/.git" ]] || [[ -f "$PROJECT_ROOT/.git" ]]
}

# 检测运行模式
detect_mode() {
    if [[ -n "${CYBER_PULSE_MODE:-}" ]]; then
        echo "$CYBER_PULSE_MODE"
        return
    fi
    if is_git_repo; then
        echo "developer"
    else
        echo "ops"
    fi
}

# 获取当前版本
get_current_version() {
    local mode
    mode=$(detect_mode)

    case "$mode" in
        developer)
            local branch
            branch=$(git -C "$PROJECT_ROOT" branch --show-current 2>/dev/null || echo "")
            if [[ -n "$branch" && "$branch" != "main" && "$branch" != "master" ]]; then
                local commit
                commit=$(git -C "$PROJECT_ROOT" rev-parse --short HEAD 2>/dev/null || echo "unknown")
                echo "$branch@$commit"
                return
            fi
            local git_version
            git_version=$(git -C "$PROJECT_ROOT" describe --tags --always 2>/dev/null || echo "")
            if [[ -n "$git_version" ]]; then
                echo "$git_version"
                return
            fi
            ;;
    esac

    # 共同 fallback 路径
    if [[ -f "$PROJECT_ROOT/.version" ]]; then
        local version_content
        version_content=$(cat "$PROJECT_ROOT/.version" 2>/dev/null)
        if [[ -n "$version_content" && "$version_content" != "" ]]; then
            echo "$version_content"
            return
        fi
    fi

    local api_version
    api_version=$(curl -s localhost:8000/health 2>/dev/null | jq -r '.version' 2>/dev/null)
    if [[ -n "$api_version" && "$api_version" != "null" ]]; then
        echo "$api_version"
        return
    fi

    echo "unknown"
}

# 获取最新版本
get_latest_version() {
    local response tag curl_exit curl_stderr
    curl_stderr=$(curl -sf https://api.github.com/repos/cyberstrat-forge/cyber-pulse/releases/latest 2>&1) || curl_exit=$?
    if [[ -n "${curl_exit:-}" && "${curl_exit:-0}" -ne 0 ]]; then
        case "${curl_exit:-0}" in
            6) echo "error:DNS解析失败，请检查网络连接" ;;
            7) echo "error:无法连接到GitHub，请检查网络" ;;
            22) echo "error:HTTP错误，可能是GitHub限流，请稍后重试" ;;
            28) echo "error:请求超时，请检查网络连接" ;;
            *) echo "error:网络请求失败(code=${curl_exit}): $curl_stderr" ;;
        esac
        return 1
    fi
    response="$curl_stderr"
    if [[ -z "$response" ]]; then
        echo "error:响应为空"
        return 1
    fi
    tag=$(echo "$response" | jq -r '.tag_name' 2>/dev/null)
    if [[ -z "$tag" || "$tag" == "null" ]]; then
        echo "error:解析失败"
        return 1
    fi
    echo "$tag"
}

# 版本比较函数
version_compare() {
    local current="$1"
    local latest="$2"
    current=${current#v}
    latest=${latest#v}
    if [[ "$current" == "$latest" ]]; then
        return 0
    fi
    local sorted
    sorted=$(printf '%s\n%s\n' "$current" "$latest" | sort -V | tail -n1)
    if [[ "$sorted" == "$current" ]]; then
        return 1
    else
        return 2
    fi
}

version_lt() {
    version_compare "$1" "$2"
    [[ $? -eq 2 ]]
}

# 写入 .version 文件
write_version_file() {
    local mode version
    mode=$(detect_mode)

    if [[ "$mode" == "developer" ]]; then
        version=$(git -C "$PROJECT_ROOT" describe --tags --always 2>/dev/null || echo "unknown")
    else
        version="${CYBER_PULSE_VERSION:-latest}"
    fi

    echo "$version" > "$PROJECT_ROOT/.version"
    print_info "版本信息已写入: .version ($version)"
}

# 检查 Docker 是否可用
check_docker() {
    if ! command -v docker &>/dev/null; then
        die "Docker 未安装。请先安装 Docker。"
    fi

    if ! docker info &>/dev/null; then
        die "Docker 服务未运行。请启动 Docker。"
    fi
}

# 检查 Docker Compose 是否可用
check_docker_compose() {
    if ! docker compose version &>/dev/null && ! command -v docker-compose &>/dev/null; then
        die "Docker Compose 未安装。"
    fi
}

# 确保 .env 文件存在
ensure_env_file() {
    if [[ ! -f "$ENV_FILE" ]]; then
        print_warning ".env 文件不存在，正在生成..."
        bash "$DEPLOY_DIR/init/generate-env.sh" --force
    fi
}

# 获取当前环境
get_current_env() {
    # 优先使用环境变量（支持 CI/CD 场景）
    if [[ -n "${CYBER_PULSE_ENV:-}" ]]; then
        echo "$CYBER_PULSE_ENV"
        return
    fi

    # 读取环境覆盖文件
    if [[ -f "$ENV_OVERRIDE_FILE" ]]; then
        cat "$ENV_OVERRIDE_FILE"
        return
    fi

    local mode
    mode=$(detect_mode)

    # 根据模式返回默认环境
    case "$mode" in
        ops)      echo "prod" ;;  # 运维者默认 prod
        developer) echo "dev" ;;   # 开发者默认 dev
    esac
}

# 设置环境
set_env() {
    local env="$1"
    case "$env" in
        dev|development)
            echo "dev" > "$ENV_OVERRIDE_FILE"
            ;;
        test|testing)
            echo "test" > "$ENV_OVERRIDE_FILE"
            ;;
        prod|production)
            echo "prod" > "$ENV_OVERRIDE_FILE"
            ;;
        *)
            print_error "无效环境: $env (可用: dev, test, prod)"
            return 1
            ;;
    esac
    print_success "环境已设置为: $(get_current_env)"
}

# 获取 Docker Compose 文件参数
get_compose_files() {
    local env="${1:-$(get_current_env)}"
    local compose_files="-f $COMPOSE_FILE --env-file $ENV_FILE"

    case "$env" in
        dev)
            compose_files="$compose_files -f $DEPLOY_DIR/docker-compose.dev.yml"
            ;;
        test)
            compose_files="$compose_files -f $DEPLOY_DIR/docker-compose.test.yml"
            ;;
        prod)
            compose_files="$compose_files -f $DEPLOY_DIR/docker-compose.prod.yml"
            ;;
        *)
            print_warning "未知环境 '$env'，使用默认配置"
            ;;
    esac

    echo "$compose_files"
}

# 显示环境信息
print_env_info() {
    local env
    env=$(get_current_env)
    echo -e "${BOLD}当前环境:${NC} ${CYAN}$env${NC}"

    case "$env" in
        dev)
            echo -e "  - DEBUG 日志级别"
            echo -e "  - 代码热重载"
            echo -e "  - 所有端口对外暴露"
            ;;
        test)
            echo -e "  - INFO 日志级别"
            echo -e "  - 中等资源限制"
            echo -e "  - 2 API workers"
            ;;
        prod)
            echo -e "  - WARNING 日志级别"
            echo -e "  - 严格资源限制"
            echo -e "  - 4 API workers"
            echo -e "  - 健康检查"
            ;;
    esac
}

# ============================================
# 命令实现
# ============================================

# deploy 命令 - 完整部署
cmd_deploy() {
    local target_env=""
    local use_local=false

    # 解析参数
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --env|-e)
                target_env="$2"
                shift 2
                ;;
            --local|-l)
                use_local=true
                shift
                ;;
            --help|-h)
                print_deploy_help
                exit 0
                ;;
            *)
                shift
                ;;
        esac
    done

    # 设置环境
    if [[ -n "$target_env" ]]; then
        set_env "$target_env" || exit 1
    fi

    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    # 如果使用 --local，添加本地构建覆盖文件
    if [[ "$use_local" == "true" ]]; then
        compose_files="$compose_files -f docker-compose.local.yml"
    fi

    print_banner
    print_header "部署 Cyber Pulse ($current_env 环境)"

    # 1. 检查依赖
    print_step "检查系统依赖..."
    if ! bash "$DEPLOY_DIR/init/check-deps.sh"; then
        die "依赖检查失败，请修复上述问题后重试"
    fi

    # 2. 生成配置
    print_step "生成安全配置..."
    if [[ -f "$ENV_FILE" ]]; then
        print_warning ".env 文件已存在，跳过配置生成"
        print_info "使用 --force 重新生成配置: cyber-pulse.sh config generate --force"
    else
        bash "$DEPLOY_DIR/init/generate-env.sh" --force
    fi

    # 3. 创建必要目录
    print_step "创建数据目录..."
    mkdir -p "$PROJECT_ROOT/data"
    mkdir -p "$PROJECT_ROOT/logs"

    # 4. 构建/拉取镜像
    cd "$DEPLOY_DIR"
    if [[ "$use_local" == "true" ]]; then
        print_step "构建本地 Docker 镜像..."

        # 获取版本用于构建
        local build_version
        build_version=$(git -C "$PROJECT_ROOT" describe --tags --always 2>/dev/null || echo "latest")
        export APP_VERSION="$build_version"
        print_info "构建版本: $build_version"

        $DOCKER_COMPOSE $compose_files build

        # 清理悬空镜像（构建产生的旧版本）
        print_step "清理悬空镜像..."
        local dangling_count
        dangling_count=$(docker images --filter "dangling=true" -q 2>/dev/null | wc -l | tr -d ' ')
        if [[ "$dangling_count" -gt 0 ]]; then
            docker image prune -f
            print_success "已清理 $dangling_count 个悬空镜像"
        else
            print_success "无悬空镜像"
        fi
    else
        print_step "拉取 Docker 镜像..."
        $DOCKER_COMPOSE $compose_files pull
    fi

    # 5. 启动服务
    print_step "启动服务..."
    $DOCKER_COMPOSE $compose_files up -d

    # 6. 等待服务就绪
    print_step "等待服务启动..."
    sleep 5

    # 7. 运行数据库迁移
    print_step "运行数据库迁移..."
    if $DOCKER_COMPOSE $compose_files exec -T api alembic upgrade head; then
        print_success "数据库迁移完成"
    else
        print_error "数据库迁移失败"
        print_info "查看日志: cyber-pulse.sh logs api"
        print_warning "entrypoint 可能会自动重试迁移，但建议手动检查"
        # 继续启动服务，允许用户检查迁移状态
    fi

    # 8. 写入版本文件
    write_version_file

    # 9. 显示状态
    print_step "服务状态:"
    $DOCKER_COMPOSE $compose_files ps

    # 10. 获取并显示 Admin Key
    echo ""
    print_step "获取 Admin API Key..."
    local admin_key
    admin_key=$($DOCKER_COMPOSE $compose_files logs api 2>&1 | grep -o "cp_live_[a-f0-9]\{32\}" | tail -1)

    echo ""
    print_success "部署完成！"
    echo ""
    print_env_info
    echo ""
    echo -e "${GREEN}访问地址:${NC}"
    echo -e "  API:      ${CYAN}http://localhost:8000${NC}"
    echo -e "  API 文档: ${CYAN}http://localhost:8000/docs${NC}"
    echo ""

    if [[ -n "$admin_key" ]]; then
        echo -e "${GREEN}Admin API Key:${NC}"
        echo -e "  ${YELLOW}${admin_key}${NC}"
        echo ""
        echo -e "${RED}  ⚠️  此 Key 仅显示一次，请立即保存！${NC}"
        echo -e "  如需重置: ${CYAN}cyber-pulse.sh admin reset${NC}"
        echo ""
    else
        echo -e "${YELLOW}Admin API Key:${NC}"
        echo -e "  未在日志中找到 Admin Key（可能已存在旧 Key）"
        echo -e "  获取方式: ${CYAN}cyber-pulse.sh admin get-key${NC}"
        echo -e "  重置方式: ${CYAN}cyber-pulse.sh admin reset --force${NC}"
        echo ""
    fi

    echo -e "${YELLOW}常用命令:${NC}"
    echo -e "  查看状态: ${CYAN}cyber-pulse.sh status${NC}"
    echo -e "  查看日志: ${CYAN}cyber-pulse.sh logs${NC}"
    echo -e "  停止服务: ${CYAN}cyber-pulse.sh stop${NC}"
    echo -e "  配置 API: ${CYAN}./scripts/api.sh configure${NC}"
}

# 打印 deploy 帮助
print_deploy_help() {
    echo ""
    echo "部署命令:"
    echo "  --env <env>    指定环境 (dev/test/prod)"
    echo "                 默认使用当前环境或 dev"
    echo "  --local, -l    使用本地构建镜像（开发测试用）"
    echo "                 默认从阿里云镜像仓库拉取"
    echo ""
    echo "示例:"
    echo "  cyber-pulse.sh deploy              # 使用当前环境部署（远程镜像）"
    echo "  cyber-pulse.sh deploy --env prod   # 部署到生产环境"
    echo "  cyber-pulse.sh deploy -e test -l   # 测试环境本地构建部署"
}

# start 命令 - 启动服务
cmd_start() {
    local target_env=""

    # 解析参数
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --env|-e)
                target_env="$2"
                shift 2
                ;;
            *)
                shift
                ;;
        esac
    done

    # 设置环境
    if [[ -n "$target_env" ]]; then
        set_env "$target_env" || exit 1
    fi

    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    print_header "启动 Cyber Pulse 服务 ($current_env 环境)"

    check_docker
    check_docker_compose
    ensure_env_file

    cd "$DEPLOY_DIR"

    print_step "启动服务..."
    $DOCKER_COMPOSE $compose_files up -d

    sleep 3
    print_step "服务状态:"
    $DOCKER_COMPOSE $compose_files ps

    print_success "服务已启动"
}

# stop 命令 - 停止服务
cmd_stop() {
    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    print_header "停止 Cyber Pulse 服务 ($current_env 环境)"

    check_docker
    check_docker_compose

    cd "$DEPLOY_DIR"

    print_step "停止服务..."
    $DOCKER_COMPOSE $compose_files down

    print_success "服务已停止"
}

# restart 命令 - 重启服务
cmd_restart() {
    local target_env=""

    # 解析参数
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --env|-e)
                target_env="$2"
                shift 2
                ;;
            *)
                shift
                ;;
        esac
    done

    # 设置环境
    if [[ -n "$target_env" ]]; then
        set_env "$target_env" || exit 1
    fi

    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    print_header "重启 Cyber Pulse 服务 ($current_env 环境)"

    check_docker
    check_docker_compose
    ensure_env_file

    cd "$DEPLOY_DIR"

    print_step "重启服务..."
    $DOCKER_COMPOSE $compose_files down
    $DOCKER_COMPOSE $compose_files up -d

    sleep 3
    print_step "服务状态:"
    $DOCKER_COMPOSE $compose_files ps

    print_success "服务已重启"
}

# status 命令 - 查看服务状态
cmd_status() {
    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    print_header "Cyber Pulse 服务状态"

    check_docker

    cd "$DEPLOY_DIR"

    # 显示环境信息
    print_env_info
    echo ""

    # 检查容器状态
    echo -e "${BOLD}容器状态:${NC}"
    $DOCKER_COMPOSE $compose_files ps

    echo ""

    # 检查健康状态
    echo -e "${BOLD}健康检查:${NC}"
    local services=("postgres" "redis" "api" "worker" "scheduler")

    for service in "${services[@]}"; do
        local status
        status=$($DOCKER_COMPOSE $compose_files ps --status running "$service" 2>/dev/null | grep -c "$service" 2>/dev/null || echo "0")
        status=$(echo "$status" | tr -d '[:space:]')

        if [[ "$status" -gt 0 ]]; then
            echo -e "  ${GREEN}[●]${NC} $service - 运行中"
        else
            echo -e "  ${RED}[○]${NC} $service - 未运行"
        fi
    done

    echo ""

    # 显示资源使用
    echo -e "${BOLD}资源使用:${NC}"
    $DOCKER_COMPOSE $compose_files top 2>/dev/null || echo "  (无运行中的容器)"
}

# logs 命令 - 查看日志
cmd_logs() {
    local service="${1:-}"
    local follow="${2:-false}"
    local tail="${3:-100}"
    local target_env="${4:-}"

    # 解析环境参数
    if [[ "$service" == "--env" || "$service" == "-e" ]]; then
        target_env="$2"
        service="${3:-}"
        follow="${4:-false}"
        tail="${5:-100}"
    fi

    # 设置环境
    if [[ -n "$target_env" ]]; then
        set_env "$target_env" || exit 1
    fi

    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    check_docker
    cd "$DEPLOY_DIR"

    local cmd_args=()
    cmd_args+=("logs")
    cmd_args+=("--tail" "$tail")

    if [[ "$follow" == "true" ]]; then
        cmd_args+=("-f")
    fi

    if [[ -n "$service" ]]; then
        cmd_args+=("$service")
    fi

    $DOCKER_COMPOSE $compose_files "${cmd_args[@]}"
}

# config 命令 - 配置管理
cmd_config() {
    local subcommand="${1:-show}"
    local reveal="${2:-false}"

    case "$subcommand" in
        show)
            print_header "配置信息"

            if [[ ! -f "$ENV_FILE" ]]; then
                print_error ".env 文件不存在"
                print_info "运行 'cyber-pulse.sh deploy' 生成配置"
                return 1
            fi

            echo -e "${BOLD}配置文件: $ENV_FILE${NC}\n"

            if [[ "$reveal" == "--reveal" || "$reveal" == "-r" ]]; then
                cat "$ENV_FILE"
            else
                # 隐藏敏感信息
                grep -E "^(POSTGRES_USER|POSTGRES_DB|API_HOST|API_PORT|LOG_LEVEL|ENVIRONMENT)=" "$ENV_FILE" 2>/dev/null || true
                echo "POSTGRES_PASSWORD=********"
                echo "SECRET_KEY=********"
                echo ""
                print_info "使用 --reveal 参数查看完整配置"
            fi
            ;;

        generate)
            local force="false"
            if [[ "${2:-}" == "--force" || "${2:-}" == "-f" ]]; then
                force="true"
            fi
            bash "$DEPLOY_DIR/init/generate-env.sh" ${force:+--force}
            ;;

        check)
            print_header "配置检查"
            bash "$DEPLOY_DIR/init/check-deps.sh"
            ;;

        *)
            print_error "未知子命令: $subcommand"
            print_config_help
            return 1
            ;;
    esac
}

# 打印 config 帮助
print_config_help() {
    echo ""
    echo "配置管理命令:"
    echo "  show [--reveal]    显示配置信息（--reveal 显示敏感信息）"
    echo "  generate [--force] 生成新配置（--force 强制覆盖）"
    echo "  check              检查配置和依赖"
}

# check-update 命令 - 检查更新
cmd_check_update() {
    print_header "检查 Cyber Pulse 更新"

    bash "$UPGRADE_DIR/check-update.sh" "$@"
}

# upgrade 命令 - 升级系统
cmd_upgrade() {
    local target_version=""
    local force="false"
    local skip_snapshot="false"
    local dry_run="false"

    # 解析参数
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --version|-v)
                target_version="$2"
                shift 2
                ;;
            --force|-f)
                force="true"
                shift
                ;;
            --skip-snapshot)
                skip_snapshot="true"
                shift
                ;;
            --dry-run)
                dry_run="true"
                shift
                ;;
            --help|-h)
                print_upgrade_help
                exit 0
                ;;
            *)
                print_error "未知参数: $1"
                print_upgrade_help
                exit 1
                ;;
        esac
    done

    print_banner
    print_header "升级 Cyber Pulse"

    # 模式和分支检测
    local mode branch
    mode=$(detect_mode)
    print_info "检测到模式: $mode"

    if [[ "$mode" == "developer" ]]; then
        branch=$(git -C "$PROJECT_ROOT" branch --show-current 2>/dev/null || echo "")
        if [[ -n "$branch" && "$branch" != "main" && "$branch" != "master" ]]; then
            print_error "当前在特性分支 '$branch'，upgrade 不适用"
            print_info "如需部署当前代码，请使用: ./scripts/cyber-pulse.sh deploy --local"
            exit 1
        fi
    fi

    if [[ "$mode" == "ops" ]]; then
        if [[ ! -f "$PROJECT_ROOT/.version" ]]; then
            print_warning ".version 文件不存在，无法确定当前版本"
        fi
    fi

    # 1. 预检查
    print_step "执行预检查..."

    # 检查 Docker
    check_docker
    check_docker_compose

    # 检查服务健康状态
    cd "$DEPLOY_DIR"
    # 临时禁用 pipefail 避免 SIGPIPE 误报
    # 当 grep -q 找到匹配后退出，docker compose ps 仍在写入会触发 SIGPIPE
    set +o pipefail
    if ! $DOCKER_COMPOSE ps 2>/dev/null | grep -q "Up"; then
        print_warning "服务未运行，建议先启动服务"
    fi
    set -o pipefail

    # 2. 确定目标版本
    if [[ -z "$target_version" ]]; then
        print_step "获取最新版本信息..."

        local version_info
        # check-update.sh 非 --json 模式输出美化横幅（LATEST_VERSION= 在其
        # 内部已被消费），直接 grep 会因 set -e + pipefail 静默退出；
        # 改用 --json 结构化输出解析
        version_info=$(bash "$UPGRADE_DIR/check-update.sh" --json 2>/dev/null) || {
            print_warning "无法检查版本更新，可能是网络问题"
        }

        if [[ -n "$version_info" ]]; then
            target_version=$(echo "$version_info" | jq -r '.latest_version // empty' 2>/dev/null || true)
        fi

        if [[ -z "$target_version" ]]; then
            print_warning "无法获取最新版本，使用 main 分支"
            target_version="main"
        fi
    fi

    print_info "目标版本: $target_version"

    # 3. Dry run 模式
    if [[ "$dry_run" == "true" ]]; then
        print_info "Dry run 模式，不会执行实际升级"
        echo ""
        echo -e "${BOLD}升级计划 ($mode 模式):${NC}"
        echo "  1. 创建快照"
        if [[ "$mode" == "ops" ]]; then
            echo "  2. 下载部署包: cyber-pulse-deploy-$target_version.tar.gz"
        else
            echo "  2. 获取代码: git fetch origin && git checkout $target_version"
        fi
        echo "  3. 拉取镜像: docker compose pull"
        echo "  4. 运行迁移: alembic upgrade head"
        echo "  5. 重启服务: docker compose up -d"
        echo "  6. 健康检查"
        echo "  7. 失败时回滚"
        echo ""
        return 0
    fi

    # 4. 确认升级
    if [[ "$force" != "true" ]]; then
        echo ""
        print_warning "升级将重启所有服务，请确保已保存工作"
        read -r -p "确认升级到 $target_version? (yes/no): " response
        if [[ "$response" != "yes" ]]; then
            print_info "升级已取消"
            exit 0
        fi
    fi

    # 5. 创建快照
    local snapshot_name=""
    if [[ "$skip_snapshot" != "true" ]]; then
        print_step "创建升级快照..."

        if bash "$UPGRADE_DIR/create-snapshot.sh"; then
            # 获取最新的快照名称
            snapshot_name=$(ls -t "$SNAPSHOTS_DIR" 2>/dev/null | head -1)
            print_success "快照已创建: $snapshot_name"
        else
            print_error "快照创建失败"
            print_warning "升级中止，请检查快照创建脚本"
            exit 1
        fi
    else
        print_warning "跳过快照创建"
    fi

    # 6. 执行升级
    local upgrade_failed="false"

    cd "$PROJECT_ROOT"

    # 获取代码（根据模式分支处理）
    # 保存当前版本用于 rollback（两种模式都需要）
    local current_version
    if [[ "$mode" == "ops" ]]; then
        current_version=$(cat "$PROJECT_ROOT/.version" 2>/dev/null || echo "unknown")
        print_info "当前版本: $current_version"
    else
        current_version=$(git branch --show-current 2>/dev/null || git describe --tags --always 2>/dev/null || echo "main")
        print_info "当前分支/版本: $current_version"
    fi

    if [[ "$mode" == "ops" ]]; then
        # ops 模式：下载部署包
        print_step "下载部署包 $target_version..."

        local download_url="https://github.com/cyberstrat-forge/cyber-pulse/releases/download/$target_version/cyber-pulse-deploy-$target_version.tar.gz"
        local temp_file="/tmp/cyber-pulse-deploy-$target_version.tar.gz"

        if curl -sL -o "$temp_file" "$download_url"; then
            print_success "部署包下载完成"

            # 解压部署包（覆盖现有文件）
            if tar -xzf "$temp_file" --strip-components=1; then
                print_success "部署包已更新"
                rm -f "$temp_file"
            else
                rm -f "$temp_file"
                print_error "部署包解压失败"
                upgrade_failed="true"
            fi
        else
            rm -f "$temp_file"
            print_error "部署包下载失败: $download_url"
            upgrade_failed="true"
        fi
    else
        # developer 模式：使用 git
        print_step "获取最新代码..."
        if ! git fetch origin; then
            print_error "git fetch 失败"
            upgrade_failed="true"
        fi

        if [[ "$upgrade_failed" != "true" ]]; then
            print_step "切换到版本 $target_version..."

            if ! git checkout "$target_version" 2>/dev/null; then
                print_warning "无法切换到 $target_version，尝试拉取远程分支"
                if ! git checkout -b "$target_version" "origin/$target_version" 2>/dev/null; then
                    print_error "无法切换到目标版本"
                    upgrade_failed="true"
                fi
            fi
        fi
    fi

    # 拉取镜像
    if [[ "$upgrade_failed" != "true" ]]; then
        print_step "拉取 Docker 镜像..."
        cd "$DEPLOY_DIR"

        if ! $DOCKER_COMPOSE pull; then
            print_error "Docker 镜像拉取失败"
            upgrade_failed="true"
        fi
    fi

    # 停止服务
    if [[ "$upgrade_failed" != "true" ]]; then
        print_step "停止服务..."
        cd "$DEPLOY_DIR"
        $DOCKER_COMPOSE down
    fi

    # 启动服务（会自动运行迁移）
    if [[ "$upgrade_failed" != "true" ]]; then
        print_step "启动服务..."
        cd "$DEPLOY_DIR"

        if ! $DOCKER_COMPOSE up -d; then
            print_error "服务启动失败"
            upgrade_failed="true"
        fi
    fi

    # 运行数据库迁移
    if [[ "$upgrade_failed" != "true" ]]; then
        print_step "运行数据库迁移..."
        sleep 5  # 等待数据库就绪

        if $DOCKER_COMPOSE exec -T api alembic upgrade head; then
            print_success "数据库迁移完成"
        else
            print_warning "数据库迁移可能已失败，请检查日志"
            print_info "查看日志: cyber-pulse.sh logs api"
        fi
    fi

    # 7. 健康检查
    if [[ "$upgrade_failed" != "true" ]]; then
        print_step "执行健康检查..."
        sleep 5

        local healthy="true"
        for service in postgres redis api worker scheduler; do
            if $DOCKER_COMPOSE ps "$service" 2>/dev/null | grep -q "Up"; then
                echo -e "  ${GREEN}[●]${NC} $service - 运行中"
            else
                echo -e "  ${RED}[○]${NC} $service - 未运行"
                healthy="false"
            fi
        done

        if [[ "$healthy" == "false" ]]; then
            print_warning "部分服务未正常运行"
            upgrade_failed="true"
        fi
    fi

    # 8. 结果处理
    if [[ "$upgrade_failed" == "true" ]]; then
        echo ""
        print_error "升级失败!"

        if [[ -n "$snapshot_name" ]]; then
            echo ""
            print_warning "正在自动回滚..."

            # 恢复快照（数据库和配置）
            if bash "$UPGRADE_DIR/restore-snapshot.sh" "$snapshot_name" --force; then
                print_success "快照已恢复"

                # 切换回原来的代码版本（根据模式分支处理）
                print_step "切换回原版本代码..."
                cd "$PROJECT_ROOT"

                if [[ "$mode" == "ops" ]]; then
                    # ops 模式：重新下载旧版本部署包
                    if [[ "$current_version" != "unknown" ]]; then
                        local rollback_url="https://github.com/cyberstrat-forge/cyber-pulse/releases/download/$current_version/cyber-pulse-deploy-$current_version.tar.gz"
                        local rollback_file="/tmp/cyber-pulse-deploy-$current_version.tar.gz"
                        if curl -sL -o "$rollback_file" "$rollback_url"; then
                            if tar -xzf "$rollback_file" --strip-components=1; then
                                print_success "已切换回版本: $current_version"
                                rm -f "$rollback_file"
                            else
                                rm -f "$rollback_file"
                                print_warning "部署包解压失败，代码未回滚"
                            fi
                        else
                            rm -f "$rollback_file"
                            print_warning "无法下载旧版本部署包: $rollback_url"
                            print_info "代码未回滚，请手动下载 $current_version 版本"
                        fi
                    else
                        print_warning "无法确定原版本，代码未回滚"
                    fi
                else
                    # developer 模式：git checkout
                    if git checkout "$current_version" 2>/dev/null; then
                        print_success "已切换回分支: $current_version"
                    else
                        print_warning "无法切换回原分支: $current_version"
                    fi
                fi

                # 重启服务
                print_step "重启服务..."
                cd "$DEPLOY_DIR"
                $DOCKER_COMPOSE down
                $DOCKER_COMPOSE up -d
                sleep 3

                print_success "回滚完成，服务已恢复"
            else
                print_error "快照恢复失败，请手动处理"
                echo "  手动回滚命令: cyber-pulse.sh snapshot restore $snapshot_name --force"
            fi
        fi

        exit 1
    else
        # 更新版本文件
        if ! echo "$target_version" > "$PROJECT_ROOT/.version" 2>/dev/null; then
            print_warning "无法写入版本文件"
        fi

        # 清理快照（升级成功后删除）
        if [[ -n "$snapshot_name" && -d "$SNAPSHOTS_DIR/$snapshot_name" ]]; then
            print_step "清理升级快照..."
            rm -rf "$SNAPSHOTS_DIR/$snapshot_name"
            print_success "快照已清理: $snapshot_name"
        fi

        echo ""
        print_success "升级完成! 当前版本: $target_version"
        echo ""
        echo -e "${GREEN}访问地址:${NC}"
        echo -e "  API:      ${CYAN}http://localhost:8000${NC}"
        echo -e "  API 文档: ${CYAN}http://localhost:8000/docs${NC}"
    fi
}

# snapshot 命令 - 快照管理
cmd_snapshot() {
    local subcommand="${1:-list}"

    case "$subcommand" in
        create)
            bash "$UPGRADE_DIR/create-snapshot.sh" "${@:2}"
            ;;
        restore)
            bash "$UPGRADE_DIR/restore-snapshot.sh" "${@:2}"
            ;;
        list)
            bash "$UPGRADE_DIR/restore-snapshot.sh" --list
            ;;
        *)
            print_error "未知子命令: $subcommand"
            print_snapshot_help
            return 1
            ;;
    esac
}

# 打印 upgrade 帮助
print_upgrade_help() {
    echo ""
    echo "升级命令:"
    echo "  [--version <ver>]  指定目标版本 (默认: 最新版本)"
    echo "  [--force]          跳过确认提示"
    echo "  [--skip-snapshot]  跳过快照创建"
    echo "  [--dry-run]        仅显示升级计划，不执行"
    echo ""
    echo "示例:"
    echo "  cyber-pulse.sh upgrade              升级到最新版本"
    echo "  cyber-pulse.sh upgrade --dry-run    预览升级计划"
    echo "  cyber-pulse.sh upgrade -v v1.2.0    升级到指定版本"
}

# backup 命令 - 创建备份
cmd_backup() {
    print_banner
    print_header "创建 Cyber Pulse 备份"

    bash "$BACKUP_DIR/create-backup.sh" "$@"
}

# restore 命令 - 从备份恢复
cmd_restore() {
    local subcommand="${1:-list}"

    case "$subcommand" in
        --list|-l)
            bash "$BACKUP_DIR/restore-backup.sh" --list
            ;;
        --from-archive)
            bash "$BACKUP_DIR/restore-backup.sh" "$@"
            ;;
        *)
            # 默认是恢复指定备份
            bash "$BACKUP_DIR/restore-backup.sh" "$@"
            ;;
    esac
}

# 打印 snapshot 帮助
print_snapshot_help() {
    echo ""
    echo "快照管理命令:"
    echo "  create [--retention <days>]  创建快照"
    echo "  restore <name> [--force]     恢复快照"
    echo "  list                         列出快照"
    echo ""
    echo "示例:"
    echo "  cyber-pulse.sh snapshot create           创建快照"
    echo "  cyber-pulse.sh snapshot list             列出快照"
    echo "  cyber-pulse.sh snapshot restore snap_1   恢复快照"
}

# 打印 backup 帮助
print_backup_help() {
    echo ""
    echo "备份管理命令:"
    echo "  backup [--no-compress]      创建完整备份"
    echo "  restore <name> [--force]    恢复指定备份"
    echo "  restore --list              列出可用备份"
    echo "  restore --from-archive <file>  从压缩包恢复"
    echo ""
    echo "示例:"
    echo "  cyber-pulse.sh backup                    创建备份"
    echo "  cyber-pulse.sh restore --list            列出备份"
    echo "  cyber-pulse.sh restore backup-xxx        恢复备份"
    echo "  cyber-pulse.sh restore backup-xxx -f     强制恢复"
}

# env 命令 - 环境管理
cmd_env() {
    local action="${1:-show}"

    case "$action" in
        show|"")
            print_header "当前环境"
            print_env_info
            ;;
        dev|development)
            set_env "dev"
            ;;
        test|testing)
            set_env "test"
            ;;
        prod|production)
            set_env "prod"
            ;;
        *)
            print_error "无效环境: $action"
            echo ""
            echo "可用环境:"
            echo "  dev   - 开发环境（热重载、调试模式）"
            echo "  test  - 测试环境（中等资源）"
            echo "  prod  - 生产环境（严格资源限制）"
            return 1
            ;;
    esac
}

# ============================================
# Admin 命令
# ============================================

cmd_admin() {
    local subcommand="${1:-help}"
    shift || true

    case "$subcommand" in
        reset)
            cmd_admin_reset "$@"
            ;;
        get-key)
            cmd_admin_get_key "$@"
            ;;
        help|--help|-h)
            print_admin_help
            ;;
        *)
            print_error "Unknown admin subcommand: $subcommand"
            print_admin_help
            exit 1
            ;;
    esac
}

cmd_admin_reset() {
    local force="false"

    # 解析参数
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --force|-f)
                force="true"
                shift
                ;;
            *)
                shift
                ;;
        esac
    done

    print_header "Reset Admin API Key"

    # Check if service is running
    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    cd "$DEPLOY_DIR"

    # Check if API is running
    if ! $DOCKER_COMPOSE $compose_files ps api 2>/dev/null | grep -q "Up"; then
        print_error "API service is not running"
        print_info "Start the service first: ./scripts/cyber-pulse.sh start"
        exit 1
    fi

    # Warning prompt (skip if --force)
    if [[ "$force" != "true" ]]; then
        print_warning "This will invalidate the current admin API key!"
        print_warning "All clients using the old key will lose access."
        echo ""
        read -r -p "Are you sure you want to reset? (yes/no): " response

        if [[ "$response" != "yes" ]]; then
            print_info "Reset cancelled"
            exit 0
        fi
    fi

    # Call API to reset admin key
    print_step "Resetting admin key..."

    # Execute Python script inside API container to reset admin key
    local result
    result=$($DOCKER_COMPOSE $compose_files exec -T api python3 -c "
import sys
sys.path.insert(0, '/app')
from cyberpulse.database import SessionLocal
from cyberpulse.api.auth import ApiClientService

db = SessionLocal()
try:
    service = ApiClientService(db)
    result = service.reset_admin_key()
    if result:
        client, plain_key = result
        print(f'OK:{plain_key}')
    else:
        print('ERROR:No admin client found')
finally:
    db.close()
" 2>&1)

    if [[ "$result" == OK:* ]]; then
        local new_key="${result#OK:}"
        echo ""
        echo -e "${GREEN}══════════════════════════════════════════════════════════════${NC}"
        echo -e "${GREEN}Admin API Key reset successfully!${NC}"
        echo -e "${GREEN}══════════════════════════════════════════════════════════════${NC}"
        echo ""
        echo -e "  New Admin API Key: ${YELLOW}${new_key}${NC}"
        echo ""
        echo -e "${RED}  IMPORTANT:${NC}"
        echo -e "  - This key is shown ONCE. Save it securely now!"
        echo -e "  - The old key is now INVALID"
        echo ""
        echo -e "${GREEN}══════════════════════════════════════════════════════════════${NC}"
    else
        print_error "Failed to reset admin key"
        echo "$result"
        exit 1
    fi
}

# 获取现有 Admin Key（不重置）
cmd_admin_get_key() {
    local current_env
    current_env=$(get_current_env)
    local compose_files
    compose_files=$(get_compose_files "$current_env")

    cd "$DEPLOY_DIR"

    # Check if API is running
    if ! $DOCKER_COMPOSE $compose_files ps api 2>/dev/null | grep -q "Up"; then
        print_error "API service is not running"
        exit 1
    fi

    # Check logs for admin key (first run only)
    local key_from_logs
    key_from_logs=$($DOCKER_COMPOSE $compose_files logs api 2>&1 | grep -o "cp_live_[a-f0-9]\{32\}" | tail -1)

    if [[ -n "$key_from_logs" ]]; then
        echo "$key_from_logs"
        return 0
    fi

    # If no key in logs, need to reset
    print_warning "No admin key found in logs. Use 'admin reset --force' to generate a new key."
    return 1
}

print_admin_help() {
    echo ""
    echo "Admin commands:"
    echo "  get-key           Get admin API key from logs (if available)"
    echo "  reset [--force]   Reset admin API key (old key becomes invalid)"
    echo "                    --force: skip confirmation prompt"
    echo ""
    echo "Examples:"
    echo "  cyber-pulse.sh admin get-key"
    echo "  cyber-pulse.sh admin reset"
    echo "  cyber-pulse.sh admin reset --force"
    echo ""
    echo "Note: Admin key is generated on first deployment and shown once."
    echo "      If lost, use 'reset' to generate a new key."
}

# 显示帮助信息
show_help() {
    print_banner

    echo "用法: cyber-pulse.sh <命令> [选项]"
    echo ""
    echo -e "${BOLD}环境选项:${NC}"
    echo "  --env <env>, -e <env>   指定环境 (dev/test/prod)"
    echo "                          默认: dev 或 .cyber-pulse-env 文件中的设置"
    echo ""
    echo -e "${BOLD}命令:${NC}"
    echo "  deploy [选项]       部署服务（完整部署流程）"
    echo "                      --env <env>    指定环境"
    echo "  start [选项]        启动服务"
    echo "                      --env <env>    指定环境"
    echo "  stop                停止服务"
    echo "  restart [选项]      重启服务"
    echo "                      --env <env>    指定环境"
    echo "  status              查看服务状态（显示当前环境）"
    echo "  logs [service] [选项] 查看日志"
    echo "                      服务: api, worker, scheduler, postgres, redis"
    echo "                      -f, --follow   实时跟踪"
    echo "                      --env <env>    指定环境"
    echo "  env <env>           设置/显示当前环境"
    echo "                      dev   - 开发环境（热重载、调试模式）"
    echo "                      test  - 测试环境（中等资源）"
    echo "                      prod  - 生产环境（严格资源限制）"
    echo "  config <subcommand> 配置管理"
    echo "                      show [--reveal]    显示配置"
    echo "                      generate [--force] 生成配置"
    echo "                      check              检查配置"
    echo "  check-update        检查更新"
    echo "  upgrade [选项]      升级系统（自动快照 + 失败回滚）"
    echo "                      --version <ver>    指定版本"
    echo "                      --dry-run          预览计划"
    echo "                      --force            跳过确认"
    echo "  snapshot <subcommand> 快照管理"
    echo "                      create             创建快照"
    echo "                      restore <name>     恢复快照"
    echo "                      list               列出快照"
    echo "  backup              创建完整备份（用于灾难恢复/迁移）"
    echo "  restore <name>      恢复备份"
    echo "                      --list             列出备份"
    echo "                      --from-archive     从压缩包恢复"
    echo "  admin <subcommand>  管理员操作"
    echo "                      reset              重置 Admin API Key"
    echo "  help                显示此帮助信息"
    echo ""
    echo -e "${BOLD}环境说明:${NC}"
    echo "  dev   开发环境"
    echo "        - DEBUG 日志级别，代码热重载"
    echo "        - 所有端口对外暴露 (8000, 5432, 6379)"
    echo "        - 单进程模式，便于调试"
    echo ""
    echo "  test  测试环境"
    echo "        - INFO 日志级别"
    echo "        - 中等资源限制"
    echo "        - 2 API workers"
    echo ""
    echo "  prod  生产环境"
    echo "        - WARNING 日志级别"
    echo "        - 严格资源限制"
    echo "        - 4 API workers，健康检查"
    echo "        - 仅 API 端口对外暴露"
    echo ""
    echo -e "${BOLD}示例:${NC}"
    echo "  cyber-pulse.sh deploy --env prod   # 部署到生产环境"
    echo "  cyber-pulse.sh env dev             # 切换到开发环境"
    echo "  cyber-pulse.sh status              # 查看状态（显示当前环境）"
    echo "  cyber-pulse.sh logs api -f         # 实时查看 API 日志"
    echo "  cyber-pulse.sh config show         # 查看配置"
    echo "  cyber-pulse.sh check-update        # 检查更新"
    echo "  cyber-pulse.sh upgrade             # 升级系统"
}

# 打印简短帮助
print_info() {
    echo -e "${BLUE}[i]${NC} $1"
}

# ============================================
# 主入口
# ============================================

main() {
    local command="${1:-help}"

    case "$command" in
        deploy)
            shift || true
            cmd_deploy "$@"
            ;;
        start)
            shift || true
            cmd_start "$@"
            ;;
        stop)
            cmd_stop
            ;;
        restart)
            shift || true
            cmd_restart "$@"
            ;;
        status)
            cmd_status
            ;;
        logs)
            shift || true
            # 解析参数
            local service=""
            local follow="false"
            local tail="100"
            local target_env=""

            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --env|-e)
                        target_env="$2"
                        shift 2
                        ;;
                    -f|--follow)
                        follow="true"
                        shift
                        ;;
                    --tail)
                        tail="$2"
                        shift 2
                        ;;
                    api|worker|scheduler|postgres|redis)
                        service="$1"
                        shift
                        ;;
                    *)
                        shift
                        ;;
                esac
            done

            if [[ -n "$target_env" ]]; then
                set_env "$target_env" || exit 1
            fi

            cmd_logs "$service" "$follow" "$tail"
            ;;
        env)
            shift || true
            cmd_env "${1:-show}"
            ;;
        config)
            cmd_config "${2:-show}" "${3:-}"
            ;;
        check-update)
            shift || true
            cmd_check_update "$@"
            ;;
        upgrade)
            cmd_upgrade "${@:2}"
            ;;
        snapshot)
            cmd_snapshot "${@:2}"
            ;;
        backup)
            cmd_backup "${@:2}"
            ;;
        restore)
            cmd_restore "${@:2}"
            ;;
        admin)
            shift || true
            cmd_admin "$@"
            ;;
        help|--help|-h)
            show_help
            ;;
        *)
            print_error "未知命令: $command"
            echo ""
            show_help
            exit 1
            ;;
    esac
}

main "$@"
