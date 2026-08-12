"""
审核 Agent：对求解 Agent 给出的多套方案进行评分与最终决策。
- 默认：基于加权评分选出最优方案，并生成结构化决策理由（完全离线）。
- 可选：若配置了云 LLM（LLM_API_KEY），调用其对候选方案给出自然语言评审意见，
  作为决策说明的补充（最终取舍仍以量化评分为准，保证可复现）。
"""
import json
import urllib.request
import urllib.error
from config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL


def _rule_rationale(plans, chosen):
    ranked = sorted(plans, key=lambda p: -p["score"])
    runner = ranked[1] if len(ranked) > 1 else None
    k = chosen["kpis"]
    txt = (f"审核Agent基于加权评分（准时交付率 + 设备利用率 - 缺料次数 - 工期惩罚）"
           f"选定【{chosen['strategy']}】方案。该方案准交率 {k['on_time_rate']*100:.0f}%、"
           f"设备利用率 {k['utilization']*100:.0f}%、缺料 {k['shortages']} 次、"
           f"总工期 {k['makespan']:.0f} 仿真分钟，综合得分 {chosen['score']}。")
    if runner:
        txt += (f" 次优为【{runner['strategy']}】方案（得分 {runner['score']}，"
                f"准交率 {runner['kpis']['on_time_rate']*100:.0f}%）。")
    return txt


def _llm_opinion(plans):
    if not LLM_API_KEY:
        return None
    summary = "\n".join(
        f"- 方案 {p['strategy']}: 准交率{p['kpis']['on_time_rate']*100:.0f}%, "
        f"利用率{p['kpis']['utilization']*100:.0f}%, 缺料{p['kpis']['shortages']}, "
        f"工期{p['kpis']['makespan']:.0f}分钟, 得分{p['kpis']['score']}"
        for p in plans)
    prompt = ("你是制造企业的生产计划审核专家。以下是排产求解器给出的多套候选方案KPI：\n"
              + summary +
              "\n请用2-3句中文给出你的评审意见，重点说明不同方案在准时交付与产线负荷上的权衡。")
    payload = {
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 300,
    }
    try:
        req = urllib.request.Request(LLM_BASE_URL.rstrip("/") + "/chat/completions",
                                     data=json.dumps(payload).encode(),
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {LLM_API_KEY}")
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
        return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"（LLM调用失败，使用规则决策：{e}）"


def decide(solve_result):
    plans = solve_result["plans"]
    if not plans:
        return {"chosen": None, "rationale": "无候选方案", "llm_used": False,
                "candidates": []}
    chosen = max(plans, key=lambda p: p["score"])
    rationale = _rule_rationale(plans, chosen)
    llm_text = _llm_opinion(plans)
    llm_used = bool(llm_text) and LLM_API_KEY != ""
    if llm_used and llm_text:
        rationale += "\n\n[云端LLM评审] " + llm_text
    return {
        "chosen_strategy": chosen["strategy"],
        "chosen_plan": chosen,
        "rationale": rationale,
        "llm_used": llm_used,
        "candidates": [
            {"strategy": p["strategy"], "kpis": p["kpis"], "score": p["score"]}
            for p in sorted(plans, key=lambda x: -x["score"])
        ],
    }
