"""
审核 Agent：多方案评分、选优与决策说明。

- 默认：按量化评分选最优，生成结构化、可复现的中文决策理由（完全离线）；
- 可选：配置 LLM 后附加自然语言评审意见，但**最终取舍仍以量化评分为准**，
  保证结果确定性——LLM 是「解释者」而非「决策者」。

LLM 调用改用带超时与重试的 HttpClient，失败时降级为纯规则决策并记录，
不影响排产链路可用性。
"""
from __future__ import annotations

from typing import List, Optional

from app.config import get_settings
from app.httpclient import HttpClient
from app.logging_setup import get_logger

log = get_logger("agent.audit")


def _rule_rationale(plans: List[dict], chosen: dict) -> str:
    ranked = sorted(plans, key=lambda p: -p["score"])
    runner = ranked[1] if len(ranked) > 1 else None
    k = chosen["kpis"]
    text = (
        f"审核 Agent 依据加权评分（准时交付率×{get_settings().scheduling.weight_on_time:g}"
        f" + 设备利用率×{get_settings().scheduling.weight_utilization:g}"
        f" − 缺料惩罚 − 工期惩罚）选定【{chosen['strategy']}】方案。"
        f"该方案准交率 {k['on_time_rate'] * 100:.0f}%、"
        f"设备利用率 {k['utilization'] * 100:.0f}%、缺料 {k['shortages']} 次、"
        f"待排(无法排入) {k['deferred']} 单、总工期 {k['makespan']:.0f} 分钟，"
        f"综合得分 {chosen['score']}。")
    if runner:
        text += (f" 次优为【{runner['strategy']}】（得分 {runner['score']}，"
                 f"准交率 {runner['kpis']['on_time_rate'] * 100:.0f}%）。")
    if k["deferred"] > 0:
        text += " 注意：存在无法排入的订单，请核查设备类型匹配或缺料阻塞策略。"
    return text


def _llm_opinion(plans: List[dict]) -> Optional[str]:
    cfg = get_settings().llm
    if not cfg.enabled:
        return None
    summary = "\n".join(
        f"- {p['strategy']}: 准交率{p['kpis']['on_time_rate'] * 100:.0f}%, "
        f"利用率{p['kpis']['utilization'] * 100:.0f}%, 缺料{p['kpis']['shortages']}, "
        f"工期{p['kpis']['makespan']:.0f}分钟, 得分{p['score']}"
        for p in plans)
    prompt = ("你是制造企业生产计划审核专家。以下是排产求解器给出的多套候选方案 KPI：\n"
              + summary +
              "\n请用 2-3 句中文点评，重点说明各方案在准时交付与产线负荷上的权衡。")
    try:
        client = HttpClient(timeout_s=cfg.timeout_s, retries=1, target="llm",
                            default_headers={"Authorization": f"Bearer {cfg.api_key}"})
        data = client.post(cfg.base_url.rstrip("/") + "/chat/completions", {
            "model": cfg.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3, "max_tokens": 300})
        return data["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        log.warning("LLM 评审调用失败，降级为规则决策", fields={"error": str(exc)})
        return None


def decide(solve_result: dict) -> dict:
    plans = solve_result["plans"]
    if not plans:
        return {"chosen_strategy": None, "chosen_plan": None,
                "rationale": "无候选方案", "llm_used": False, "candidates": []}
    chosen = max(plans, key=lambda p: (p["score"], p["kpis"]["on_time_rate"]))
    rationale = _rule_rationale(plans, chosen)
    llm_text = _llm_opinion(plans)
    if llm_text:
        rationale += "\n\n[云端 LLM 评审] " + llm_text
    return {
        "chosen_strategy": chosen["strategy"],
        "chosen_plan": chosen,
        "rationale": rationale,
        "llm_used": bool(llm_text),
        "candidates": [{"strategy": p["strategy"], "kpis": p["kpis"],
                        "score": p["score"]}
                       for p in sorted(plans, key=lambda x: -x["score"])],
    }
