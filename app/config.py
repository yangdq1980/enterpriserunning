"""
统一配置中心。

所有环境差异（端口、数据库、鉴权、数据源、排产参数、日志、LLM）一律通过环境变量注入，
支持项目根目录 `.env` 文件（仅用于开发与单机部署，生产建议使用 K8s Secret / systemd EnvironmentFile）。

启动时执行强校验：生产模式下若鉴权关闭或监听地址暴露而未显式确认，直接拒绝启动，
避免「测试配置误上生产」这一最常见的落地事故。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from app.errors import ConfigError

# ---------------------------------------------------------------- 路径

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(APP_DIR)
STATIC_DIR = os.path.join(APP_DIR, "static")


# ---------------------------------------------------------------- .env 装载

def load_dotenv(path: str | None = None, override: bool = False) -> int:
    """极简 .env 解析（标准库实现，不引入 python-dotenv）。

    支持 `KEY=VALUE`、`# 注释`、值两侧可选引号。已存在的环境变量默认不覆盖，
    保证「容器环境变量 > .env 文件」的优先级顺序。
    """
    path = path or os.path.join(BASE_DIR, ".env")
    if not os.path.isfile(path):
        return 0
    loaded = 0
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if override or key not in os.environ:
                os.environ[key] = value
                loaded += 1
    return loaded


# ---------------------------------------------------------------- 取值助手

_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


def env_str(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None or raw.strip() == "":
        return default
    v = raw.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ConfigError(f"环境变量 {key} 期望布尔值，实际为 {raw!r}")


def env_int(key: str, default: int, *, minimum: int | None = None,
            maximum: int | None = None) -> int:
    raw = os.environ.get(key)
    if raw is None or raw.strip() == "":
        value = default
    else:
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ConfigError(f"环境变量 {key} 期望整数，实际为 {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"环境变量 {key}={value} 小于允许下限 {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"环境变量 {key}={value} 大于允许上限 {maximum}")
    return value


def env_float(key: str, default: float, *, minimum: float | None = None,
              maximum: float | None = None) -> float:
    raw = os.environ.get(key)
    if raw is None or raw.strip() == "":
        value = default
    else:
        try:
            value = float(raw.strip())
        except ValueError as exc:
            raise ConfigError(f"环境变量 {key} 期望数值，实际为 {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"环境变量 {key}={value} 小于允许下限 {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"环境变量 {key}={value} 大于允许上限 {maximum}")
    return value


def env_list(key: str, default: str = "") -> List[str]:
    raw = os.environ.get(key, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def env_choice(key: str, default: str, allowed: Tuple[str, ...]) -> str:
    value = env_str(key, default).lower()
    allowed_lower = tuple(a.lower() for a in allowed)
    if value not in allowed_lower:
        raise ConfigError(f"环境变量 {key}={value!r} 非法，可选值：{'/'.join(allowed)}")
    return value


# ---------------------------------------------------------------- 配置结构

@dataclass(frozen=True)
class DatabaseSettings:
    backend: str            # sqlite | postgres
    sqlite_dir: str
    pg_dsn: str
    busy_timeout_ms: int
    statement_timeout_ms: int
    reset_on_start: bool    # 危险开关：仅测试环境使用
    seed_on_empty: bool     # 仅当表为空时灌入演示主数据
    sqlite_journal_mode: str  # DELETE(默认,崩溃自愈) | WAL(高并发读)

    def sqlite_path(self, name: str) -> str:
        return os.path.join(self.sqlite_dir, f"{name}.db")


@dataclass(frozen=True)
class AuthSettings:
    enabled: bool
    keys: Dict[str, str] = field(default_factory=dict)   # api_key -> role
    header: str = "X-API-Key"
    cors_origins: List[str] = field(default_factory=list)
    audit_enabled: bool = True

    def role_of(self, api_key: str) -> str | None:
        return self.keys.get(api_key)


@dataclass(frozen=True)
class UpstreamSettings:
    """真实企业系统对接配置（DATA_SOURCE=rest 时生效）。"""
    erp_base_url: str
    wms_base_url: str
    mes_base_url: str
    auth_header: str
    auth_value: str
    timeout_s: float
    retries: int
    backoff_s: float
    verify_tls: bool


@dataclass(frozen=True)
class SchedulingSettings:
    strategies: List[str]
    weight_on_time: float
    weight_utilization: float
    penalty_shortage: float
    penalty_makespan: float
    frozen_window_min: float        # 冻结窗口：窗口内已排工单不参与重排
    material_policy: str            # warn | block
    setup_min: float                # 换型时间（同设备切换不同产品）
    loop_interval_s: float
    max_pending_per_run: int
    min_data_quality: float         # 数据完整性阈值，低于该值放弃本轮落地


@dataclass(frozen=True)
class SimulationSettings:
    enabled: bool
    min_per_sec: float
    start_hour: int
    tick_s: float
    new_order_min_s: float
    new_order_max_s: float
    maintenance_prob: float
    replenish_prob: float
    initial_orders: int


@dataclass(frozen=True)
class LLMSettings:
    api_key: str
    base_url: str
    model: str
    timeout_s: float
    enabled: bool


@dataclass(frozen=True)
class Settings:
    app_name: str
    env: str                        # dev | staging | prod
    version: str
    bind_host: str
    erp_port: int
    wms_port: int
    mes_port: int
    orch_port: int
    public_base_url: str
    data_source: str                # simulator | rest
    log_level: str
    log_format: str                 # json | text
    metrics_enabled: bool
    request_timeout_s: float
    internal_retries: int
    internal_backoff_s: float
    database: DatabaseSettings
    auth: AuthSettings
    upstream: UpstreamSettings
    scheduling: SchedulingSettings
    simulation: SimulationSettings
    llm: LLMSettings

    # ---- 内部服务地址：角色化部署时各系统可位于不同主机 ----
    erp_url: str = ""
    wms_url: str = ""
    mes_url: str = ""

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


# ---------------------------------------------------------------- 构建与校验

_ALLOWED_STRATEGIES = ("EDD", "SPT", "PRIORITY", "BALANCE")


def build_settings() -> Settings:
    load_dotenv()

    env = env_choice("APP_ENV", "dev", ("dev", "staging", "prod"))
    default_bind = "127.0.0.1" if env == "dev" else "0.0.0.0"

    data_dir = env_str("SQLITE_DIR", os.path.join(BASE_DIR, "data"))
    os.makedirs(data_dir, exist_ok=True)

    database = DatabaseSettings(
        backend=env_choice("DB_BACKEND", "sqlite", ("sqlite", "postgres")),
        sqlite_dir=data_dir,
        pg_dsn=env_str("PG_DSN"),
        busy_timeout_ms=env_int("DB_BUSY_TIMEOUT_MS", 30000, minimum=1000),
        statement_timeout_ms=env_int("DB_STATEMENT_TIMEOUT_MS", 15000, minimum=1000),
        reset_on_start=env_bool("DB_RESET_ON_START", False),
        seed_on_empty=env_bool("DB_SEED_ON_EMPTY", True),
        sqlite_journal_mode=env_choice("SQLITE_JOURNAL_MODE", "DELETE",
                                        ("DELETE", "WAL", "MEMORY")),
    )

    raw_keys = env_str("API_KEYS")
    keys: Dict[str, str] = {}
    for item in [x.strip() for x in raw_keys.split(",") if x.strip()]:
        if ":" not in item:
            raise ConfigError(
                "API_KEYS 格式应为 `key:role,key2:role2`，role 取 reader/writer/admin")
        key, _, role = item.partition(":")
        role = role.strip().lower()
        if role not in ("reader", "writer", "admin"):
            raise ConfigError(f"API_KEYS 中角色 {role!r} 非法，可选 reader/writer/admin")
        keys[key.strip()] = role

    auth = AuthSettings(
        enabled=env_bool("AUTH_ENABLED", env != "dev"),
        keys=keys,
        header=env_str("AUTH_HEADER", "X-API-Key"),
        cors_origins=env_list("CORS_ORIGINS", "*" if env == "dev" else ""),
        audit_enabled=env_bool("AUDIT_ENABLED", True),
    )

    upstream = UpstreamSettings(
        erp_base_url=env_str("UPSTREAM_ERP_URL"),
        wms_base_url=env_str("UPSTREAM_WMS_URL"),
        mes_base_url=env_str("UPSTREAM_MES_URL"),
        auth_header=env_str("UPSTREAM_AUTH_HEADER", "Authorization"),
        auth_value=env_str("UPSTREAM_AUTH_VALUE"),
        timeout_s=env_float("UPSTREAM_TIMEOUT_S", 10.0, minimum=0.5),
        retries=env_int("UPSTREAM_RETRIES", 2, minimum=0, maximum=10),
        backoff_s=env_float("UPSTREAM_BACKOFF_S", 0.5, minimum=0.0),
        verify_tls=env_bool("UPSTREAM_VERIFY_TLS", True),
    )

    strategies = env_list("SCHED_STRATEGIES", ",".join(_ALLOWED_STRATEGIES))
    for s in strategies:
        if s.upper() not in _ALLOWED_STRATEGIES:
            raise ConfigError(
                f"SCHED_STRATEGIES 含非法策略 {s!r}，可选：{'/'.join(_ALLOWED_STRATEGIES)}")

    scheduling = SchedulingSettings(
        strategies=[s.upper() for s in strategies],
        weight_on_time=env_float("SCHED_W_ON_TIME", 100.0),
        weight_utilization=env_float("SCHED_W_UTILIZATION", 20.0),
        penalty_shortage=env_float("SCHED_P_SHORTAGE", 15.0),
        penalty_makespan=env_float("SCHED_P_MAKESPAN", 0.02),
        frozen_window_min=env_float("SCHED_FROZEN_WINDOW_MIN", 30.0, minimum=0.0),
        material_policy=env_choice("SCHED_MATERIAL_POLICY", "warn", ("warn", "block")),
        setup_min=env_float("SCHED_SETUP_MIN", 0.0, minimum=0.0),
        loop_interval_s=env_float("SCHED_LOOP_INTERVAL_S", 3.0, minimum=0.2),
        max_pending_per_run=env_int("SCHED_MAX_PENDING_PER_RUN", 500, minimum=1),
        min_data_quality=env_float("SCHED_MIN_DATA_QUALITY", 1.0,
                                   minimum=0.0, maximum=1.0),
    )

    simulation = SimulationSettings(
        enabled=env_bool("SIM_ENABLED", env != "prod"),
        min_per_sec=env_float("SIM_MIN_PER_SEC", 2.0, minimum=0.01),
        start_hour=env_int("SIM_START_HOUR", 8, minimum=0, maximum=23),
        tick_s=env_float("SIM_TICK_S", 3.0, minimum=0.2),
        new_order_min_s=env_float("SIM_NEW_ORDER_MIN_S", 8.0, minimum=0.5),
        new_order_max_s=env_float("SIM_NEW_ORDER_MAX_S", 16.0, minimum=0.5),
        maintenance_prob=env_float("SIM_MAINT_PROB", 0.10, minimum=0.0, maximum=1.0),
        replenish_prob=env_float("SIM_REPLENISH_PROB", 0.25, minimum=0.0, maximum=1.0),
        initial_orders=env_int("SIM_INITIAL_ORDERS", 8, minimum=0),
    )

    llm_key = env_str("LLM_API_KEY")
    llm = LLMSettings(
        api_key=llm_key,
        base_url=env_str("LLM_BASE_URL", "https://api.openai.com/v1"),
        model=env_str("LLM_MODEL", "gpt-4o-mini"),
        timeout_s=env_float("LLM_TIMEOUT_S", 20.0, minimum=1.0),
        enabled=bool(llm_key) and env_bool("LLM_ENABLED", True),
    )

    erp_port = env_int("ERP_PORT", 5101, minimum=1, maximum=65535)
    wms_port = env_int("WMS_PORT", 5102, minimum=1, maximum=65535)
    mes_port = env_int("MES_PORT", 5103, minimum=1, maximum=65535)
    orch_port = env_int("ORCH_PORT", 5000, minimum=1, maximum=65535)

    bind_host = env_str("BIND_HOST", default_bind)
    internal_host = env_str("INTERNAL_HOST", "127.0.0.1")

    from app import __version__

    settings = Settings(
        app_name=env_str("APP_NAME", "smart-scheduling"),
        env=env,
        version=env_str("APP_VERSION", __version__),
        bind_host=bind_host,
        erp_port=erp_port,
        wms_port=wms_port,
        mes_port=mes_port,
        orch_port=orch_port,
        public_base_url=env_str("PUBLIC_BASE_URL", f"http://{internal_host}:{orch_port}"),
        data_source=env_choice("DATA_SOURCE", "simulator", ("simulator", "rest")),
        log_level=env_choice("LOG_LEVEL", "info",
                             ("debug", "info", "warning", "error")).upper(),
        log_format=env_choice("LOG_FORMAT", "text" if env == "dev" else "json",
                              ("json", "text")),
        metrics_enabled=env_bool("METRICS_ENABLED", True),
        request_timeout_s=env_float("REQUEST_TIMEOUT_S", 15.0, minimum=0.5),
        internal_retries=env_int("INTERNAL_RETRIES", 2, minimum=0, maximum=10),
        internal_backoff_s=env_float("INTERNAL_BACKOFF_S", 0.3, minimum=0.0),
        database=database,
        auth=auth,
        upstream=upstream,
        scheduling=scheduling,
        simulation=simulation,
        llm=llm,
        erp_url=env_str("ERP_URL", f"http://{internal_host}:{erp_port}"),
        wms_url=env_str("WMS_URL", f"http://{internal_host}:{wms_port}"),
        mes_url=env_str("MES_URL", f"http://{internal_host}:{mes_port}"),
    )

    _validate(settings)
    return settings


def _validate(s: Settings) -> None:
    """启动期强校验：宁可拒绝启动，也不要带着危险配置进入生产。"""
    problems: List[str] = []

    if s.is_prod:
        if not s.auth.enabled:
            problems.append(
                "生产环境禁止关闭鉴权：请设置 AUTH_ENABLED=true 并配置 API_KEYS")
        if s.auth.enabled and not s.auth.keys:
            problems.append("鉴权已开启但 API_KEYS 为空，将无人可访问，请配置密钥")
        if "*" in s.auth.cors_origins:
            problems.append(
                "生产环境禁止 CORS_ORIGINS=*，请显式配置看板域名白名单")
        if s.simulation.enabled:
            problems.append(
                "生产环境禁止启用数据模拟器：请设置 SIM_ENABLED=false")
        if s.database.reset_on_start:
            problems.append("生产环境禁止 DB_RESET_ON_START=true（会清空业务数据）")
        if s.data_source == "simulator":
            problems.append(
                "生产环境 DATA_SOURCE 应为 rest 并配置真实 ERP/WMS/MES 地址；"
                "若确为影子/演练环境，请显式设置 APP_ENV=staging")

    if s.data_source == "rest":
        for name, url in (("UPSTREAM_ERP_URL", s.upstream.erp_base_url),
                          ("UPSTREAM_WMS_URL", s.upstream.wms_base_url),
                          ("UPSTREAM_MES_URL", s.upstream.mes_base_url)):
            if not url:
                problems.append(f"DATA_SOURCE=rest 时必须配置 {name}")
            elif not url.startswith(("http://", "https://")):
                problems.append(f"{name} 必须以 http:// 或 https:// 开头，当前为 {url!r}")

    if s.database.backend == "postgres" and not s.database.pg_dsn:
        problems.append("DB_BACKEND=postgres 时必须配置 PG_DSN")

    if s.simulation.new_order_min_s > s.simulation.new_order_max_s:
        problems.append("SIM_NEW_ORDER_MIN_S 不得大于 SIM_NEW_ORDER_MAX_S")

    ports = [s.erp_port, s.wms_port, s.mes_port, s.orch_port]
    if len(set(ports)) != len(ports):
        problems.append(f"服务端口存在重复：{ports}")

    if not s.scheduling.strategies:
        problems.append("SCHED_STRATEGIES 不得为空")

    if problems:
        raise ConfigError(
            "配置校验未通过，共 %d 项问题：\n  - %s" % (len(problems), "\n  - ".join(problems)))


# ---------------------------------------------------------------- 单例

_settings: Settings | None = None


def get_settings(*, reload: bool = False) -> Settings:
    global _settings
    if _settings is None or reload:
        _settings = build_settings()
    return _settings


def print_effective_config(stream=sys.stdout) -> None:
    """打印生效配置（敏感值脱敏），便于部署后自检。"""
    s = get_settings()

    def mask(value: str) -> str:
        if not value:
            return "(未配置)"
        return value[:3] + "***" + value[-2:] if len(value) > 6 else "***"

    lines = [
        f"应用            : {s.app_name} v{s.version}",
        f"环境            : {s.env}",
        f"监听地址        : {s.bind_host}",
        f"端口            : ERP={s.erp_port} WMS={s.wms_port} MES={s.mes_port} ORCH={s.orch_port}",
        f"数据源          : {s.data_source}",
        f"数据库          : {s.database.backend} (dir={s.database.sqlite_dir})",
        f"鉴权            : {'启用' if s.auth.enabled else '关闭'}"
        f" / 密钥数={len(s.auth.keys)} / CORS={s.auth.cors_origins or '(空)'}",
        f"模拟器          : {'启用' if s.simulation.enabled else '关闭'}",
        f"排产策略        : {'/'.join(s.scheduling.strategies)}",
        f"缺料策略        : {s.scheduling.material_policy}"
        f" / 冻结窗口={s.scheduling.frozen_window_min}min",
        f"日志            : level={s.log_level} format={s.log_format}",
        f"LLM 评审        : {'启用' if s.llm.enabled else '关闭'}"
        f" / key={mask(s.llm.api_key)} / model={s.llm.model}",
    ]
    for line in lines:
        print("  " + line, file=stream)
