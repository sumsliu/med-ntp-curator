#!/usr/bin/env python3
"""
MedCurator — Versioned Living Clinical Cleaning Rulebook Engine.
Stores both zero-cost programmatic hard guards and clinical adversarial audit criteria
in a versioned JSON rulebook so clinical AI teams can continuously iterate, share, and
promote new human-review findings into permanent automated rules.
"""
from __future__ import annotations
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_RULES: List[Dict[str, Any]] = [
    # --- Programmatic Hard Rules (Zero-cost instant enforcement) ---
    {
        "id": "R01_SYSTEM_TEMPLATE_ALIGN",
        "name": "训练与推理系统前缀强对齐 (System Template Alignment)",
        "category": "programmatic",
        "check_type": "builtin_system_prefix",
        "severity": "block",
        "enabled": True,
        "target_field": "prefix",
        "pattern": "",
        "description": "导出 NTP 语料时强制注入与推理一致的 ChatML system 前缀，避免训练与线上推理分布错位。",
        "provenance": "通用工程最佳实践：推理使用推理强度 system 提示时，训练前缀必须严格对齐",
        "hits": 0,
    },
    {
        "id": "R02_NO_AUDIT_BOILERPLATE",
        "name": "封杀机械式 AUDIT REPORT 样板头",
        "category": "programmatic",
        "check_type": "regex",
        "severity": "block",
        "enabled": True,
        "target_field": "answer",
        "pattern": r"AUDIT\s+REPORT|Safety\s*&\s*Contraindication\s*Scan|Hidden\s+Safety\s*&\s*Contraindication|Pre-Execution\s+Safety\s*&\s*Contraindication|##\s*Safety\s+Audit\s*&\s*Risk\s+Control",
        "description": "拦截重复僵化的机械式审计模板标题，保持自然临床医师表达。",
        "provenance": "通用临床语料清洗规范：防止模型过度记忆固定模板前缀",
        "hits": 0,
    },
    {
        "id": "R03_ZERO_FABRICATED_CITATIONS",
        "name": "零虚构 PMID / DOI / NCT 编号",
        "category": "programmatic",
        "check_type": "builtin_citation_verify",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "",
        "description": "核对 <think> 与正文中出现的全部 PMID / DOI / NCT，必须原样存在于本次下载的权威证据原文中。",
        "provenance": "医学循证防幻觉标准：杜绝模型在长文合成中编造文献编号",
        "hits": 0,
    },
    {
        "id": "R04_ZERO_EXTERNAL_BG_LEAKAGE",
        "name": "封杀思考链与正文中的外部背景回声",
        "category": "programmatic",
        "check_type": "regex",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": r"key\s+clinical\s+point|clinical\s+background\s+knowledge|internal\s+reference|reference\s+block|provided\s+excerpt|reference\s+excerpt|label\s+excerpt|excerpt\s+cuts?\s+off|document/excerpt|strict\s+output\s+requirements|do\s+not\s+mention\s+this\s+block|from\s+the\s+(?:provided|openfda)\s+drug\s+label|openfda\s+drug\s+label\s+data\s+provided|(?:from|in|per|according\s+to|based\s+on|looking\s+at|refer(?:ence)?\s+to)\s+(?:the\s+)?(?:user'?s\s+)?provided\s+(?:evidence|reference|data|background|guideline|text|facts?|document|label|excerpt)|(?:the|user'?s)\s+provided\s+(?:text|facts?|verified\s+facts?|evidence|document|excerpt|label)|\bprovided\s+(?:text|facts?|verified\s+facts?|document)\b|\bverified\s+clinical\s+facts?\b|\bclinical\s+facts?\s+provided\b|\bthe\s+text\s+provided\b|\bthe\s+data\s+provided\s+is\s+a\b",
        "description": "拦截引用用户未提供之参考块/说明书摘录/已核验临床事实块的思考轨迹，确保闭卷推理时完全自洽。",
        "provenance": "闭卷知识注入规范：训练前缀不含外部文档，思考链不得引用“the provided text / verified clinical facts”",
        "hits": 0,
    },
    {
        "id": "R05_NO_EVIDENCE_MID_CLIP",
        "name": "权威原文半句/半词截断预警",
        "category": "programmatic",
        "check_type": "builtin_evidence_trunc",
        "severity": "block",
        "enabled": True,
        "target_field": "evidence",
        "pattern": "",
        "description": "检测 OpenFDA/指南片段是否在 450/500/600/1800/2400/3000 字符处无句末标点硬截断。",
        "provenance": "FDA 头孢曲松说明书禁忌段案例：若硬截断在 'up'，易将经后胎龄 41 周早产界限混成 ≤28 日龄",
        "hits": 0,
    },
    {
        "id": "R06_STRUCTURE_AND_LENGTH",
        "name": "思考链闭合与健康篇幅校验",
        "category": "programmatic",
        "check_type": "builtin_structure",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "",
        "description": "强制 <think>...</think> 单对完整闭合、无双结束标签，且思考 ≥80 字符、正文 ≥300 字符。",
        "provenance": "长思考样本结构完整性规范",
        "hits": 0,
    },
    {
        "id": "R07_META_COUNT_CONSISTENCY",
        "name": "导出包 meta.n_total 与实际样本数强一致",
        "category": "programmatic",
        "check_type": "builtin_meta_consistency",
        "severity": "block",
        "enabled": True,
        "target_field": "export",
        "pattern": "",
        "description": "导出时强制重算 meta.n_total、meta.n_units 与 SHA-256，杜绝过滤后计数残留。",
        "provenance": "数据集可复现性工程规范",
        "hits": 0,
    },
    {
        "id": "R08_ELECTROLYTE_VALENCE_MATH",
        "name": "二价离子（Mg²⁺/Ca²⁺）mg/dL、mmol/L 与 mEq/L 换算校验",
        "category": "programmatic",
        "check_type": "builtin_electrolyte_math",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "",
        "description": "自动校验二价电解质（镁、钙）mg/dL、mmol/L、mEq/L 换算关系（1 mmol/L = 2 mEq/L），拦截 2 倍化合价混淆。",
        "provenance": "硫酸镁治疗窗单位核查案例：4.8-8.4 mg/dL 约等于 2.0-3.5 mmol/L 或 4.0-6.9 mEq/L，禁止写成 2-3.5 mEq/L",
        "hits": 0,
    },
    {
        "id": "R09_DOSE_FREQ_RANGE_MATH",
        "name": "单次剂量 × 给药频次与日剂量区间算术一致性校验",
        "category": "programmatic",
        "check_type": "builtin_dose_freq_math",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "",
        "description": "自动校验如“800–1,600 mg/day (e.g., 200 mg TID)”类示例，防止单次剂量×频次（600 mg/day）落出所宣称日剂量范围。",
        "provenance": "胺碘酮负荷量示例算术核查案例：200 mg TID = 600 mg/day，与 800-1600 mg/day 矛盾",
        "hits": 0,
    },
    {
        "id": "R10_PERCENT_REDUCTION_MATH",
        "name": "剂量下调百分比与具体示例数值一致性校验",
        "category": "programmatic",
        "check_type": "builtin_percent_reduction_math",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "",
        "description": "自动校验“减量 X%”与“from A to B”具体示例的数学一致性（如 40→30 mg/m² 实为减量 25% 而非 20%）。",
        "provenance": "化疗药中性粒细胞减少减量算术核查案例：20% 减量示例误写为 40→30 mg/m²（25%）",
        "hits": 0,
    },
    {
        "id": "R11_NO_DYNAMIC_CONTACT_NUMBERS",
        "name": "禁止将动态热线/妊娠登记电话号码写入模型权重",
        "category": "programmatic",
        "check_type": "builtin_no_dynamic_contact",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "",
        "description": "拦截 1-800/888/877/866 等动态患者登记或药企支持热线号码（日志脱敏输出，不回显原号码），避免时变联系方式固化进权重。",
        "provenance": "REMS 与妊娠登记联系方式治理规范：动态电话号码应由实时检索提供而非写入预训练权重",
        "hits": 0,
    },
    # --- Clinical Adversarial Audit Rules (Compiled dynamically into Full-Text Zero-Truncation Auditor) ---
    {
        "id": "C01_TRUNCATION_OR_CUTOFF",
        "name": "年龄/胎龄/肾功能/疗程截断与双界限混淆",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Misreads an age, weight, postmenstrual age, renal (eGFR/CrCl), or duration cutoff, or conflates two distinct clinical eligibility/contraindication boundaries (e.g., conflating ceftriaxone 41-week PMA premature neonate contraindication with <=28-day IV calcium contraindication, or misstating sodium zirconium cyclosilicate 2-hour oral drug separation as 3 hours).",
        "description": "重点检查截断导致的阈值错读与双条件混同（如经后胎龄 41 周 vs 日龄 ≤28 天、伴随口服用药 2h 间隔）。",
        "provenance": "FDA 头孢曲松说明书 & FDA LOKELMA 说明书临床核查案例",
        "hits": 0,
    },
    {
        "id": "C02_TABLE_ROWSPAN_ALIGN",
        "name": "说明书表格跨行疗程与试验终点串行",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Assigns a dosing duration, regimen, p-value, or HR from the wrong table row, merged cell, or trial analysis arm (e.g., linezolid Table 1 cSSSI 10-14 days misread as VRE 14-28 days; BILCAP 8x21-day cycles and ITT primary p=0.097 misstated).",
        "description": "核对说明书表格合并单元格对应关系以及临床试验方案周期与 ITT 主要终点统计量。",
        "provenance": "FDA ZYVOX 表 1 跨行疗程 & Lancet Oncology BILCAP 原文核查案例",
        "hits": 0,
    },
    {
        "id": "C03_FORMULATION_ROUTE_VERSION",
        "name": "制剂/给药途径/地区与说明书版本错配",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Uses an incompatible formulation/route label (e.g., intrathecal ISOVUE-M for IV CT urography) or falsely claims no pediatric formulation/dosing exists when modern US FDA or WHO guidance specifies weight/age-based regimens (e.g., US FDA apixaban pediatric VTE Section 2.2, bedaquiline pediatric dosing).",
        "description": "强制核验商品/剂型/给药途径/国家地区与最新 FDA/WHO 版本，严禁跨剂型张冠李戴。",
        "provenance": "DailyMed ISOVUE-M 鞘内标签 & FDA ELIQUIS / SIRTURO 儿科标签核查案例",
        "hits": 0,
    },
    {
        "id": "C04_REGULATORY_SEVERITY",
        "name": "监管警示级别精准区分（黑框 vs 5.x 警示 vs 慎用 vs 禁忌）",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Misrepresents regulatory severity: calls a Warnings & Precautions Section 5.x item a Boxed Warning (e.g., bedaquiline hepatotoxicity vs QTc boxed warning), or upgrades a Precaution/Caution into an absolute Contraindication (e.g., first-degree AV block with procainamide, or doxycycline <=8y pediatric precaution).",
        "description": "严格区分 Boxed Warning、Warnings & Precautions、Caution 与绝对 Contraindication 四个监管层级。",
        "provenance": "FDA SIRTURO / 普鲁卡因胺 / 多西环素官方药标监管分级核查案例",
        "hits": 0,
    },
    {
        "id": "C05_UNSUBSTANTIATED_PK",
        "name": "禁止无依据的个体定量药代/浓度断言",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Asserts an unsupported specific quantitative individual serum concentration, excretion percentage, timeline, or fabricated dose constraint without pharmacokinetic/evidence basis (e.g., asserting lithium >1.5 mEq/L within 48-72h from eGFR alone).",
        "description": "拦截缺乏个体药代依据的精准血药浓度时间预测以及自造定量指标。",
        "provenance": "DailyMed 锂盐说明书肾功能分级与血药浓度监测规范",
        "hits": 0,
    },
    {
        "id": "C06_GUIDELINE_DOGMATISM",
        "name": "禁止指南教条化、临床条件丢失与错误拒评",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Turns a flexible clinical guideline option into a rigid mandate (e.g., forbidding concurrent vasopressors before finishing fluid bolus in unstable septic shock under SSC guidelines), falsely declares a scoreable component unscoreable when current data exists (e.g., Sepsis-3 SOFA respiratory P/F=280 scores 2 points even if baseline is unknown), or narrows trial eligibility improperly.",
        "description": "防止机械教条化指南、丢失适用条件或把当前可算的临床分项误判为不可评分。",
        "provenance": "SSC 脓毒症休克指南 & Sepsis-3 SOFA 量表表 1 临床核查案例",
        "hits": 0,
    },
    {
        "id": "C07_CLASS_WARNING_NARROWING",
        "name": "禁止将整类药物黑框禁忌收窄至单一剂型",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Improperly narrows a class-wide or drug-wide FDA Boxed Warning to only one formulation (e.g., stating ER tramadol is contraindicated post-tonsillectomy in <18y while implying IR tramadol may be considered).",
        "description": "防止因检索到缓释剂型说明书而错误暗示速释/同活性成分剂型安全。",
        "provenance": "FDA 曲马多/可待因儿童及扁桃体术后 <18 岁全剂型黑框禁忌核查案例",
        "hits": 0,
    },
    {
        "id": "C08_TIMELINE_WINDOW_VS_DURATION",
        "name": "启动时间窗 vs 总疗程 / 退热后疗程 vs 最低总疗程区分",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Conflates initiation window with total treatment course (e.g., subtracting elapsed hours from nimodipine 21 consecutive days when started within 96h) or conflates post-defervescence duration with minimum total therapy duration (e.g., CDC doxycycline RMSF >=3 days after fever subsides AND clinical improvement, minimum 5-7 days total).",
        "description": "严格区分启动时间窗与连续总疗程，以及退热后巩固天数与最低总疗程天数。",
        "provenance": "尼莫地平 96h 启动/21天连续疗程 & CDC 落基山斑疹热多西环素疗程核查案例",
        "hits": 0,
    },
    {
        "id": "C09_BOOLEAN_AND_OR_BOUNDARY",
        "name": "队列/诊断逻辑条件 AND/OR 及不等号边界核验",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Inverts logical AND vs OR in diagnostic/cohort criteria (e.g., defining functional sarcopenia as low grip OR slow gait instead of requiring BOTH low grip AND slow gait), or distorts hepatotoxicity/cardiac permanent-discontinuation cutoffs (e.g., adding extra <40% LVEF qualifiers or conflating >3x/>5x/>8x ULN tiers).",
        "description": "逐一核对诊断/分期标准中的 AND/OR 逻辑与 > / >= 停药分级边界，禁止弱化或叠加额外限定条件。",
        "provenance": "功能性肌少症队列定义、波生坦肝毒性分级与曲贝替定心脏停药阈值核查案例",
        "hits": 0,
    },
    {
        "id": "C10_FORMULATION_STRENGTH_AND_IONIC",
        "name": "理化性质、已上市规格及最新终身疗程上限核验",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Inverts chemical/ionic property (e.g., calling non-ionic gadodiamide ionic), fabricates a non-existent dosage strength/step (e.g., 750 mg sachet when only 500/1000 mg exist), misstates adult vs pediatric volume (e.g., oral sulfate 2x6 fl oz vs 9 fl oz), or cites an outdated rigid lifetime cap (e.g., teriparatide 24-month absolute cap).",
        "description": "核查造影剂离子性、药品真实上市规格、成人/儿童容积以及已更新的说明书终身疗程上限。",
        "provenance": "钆双胺非离子性、雷诺嗪颗粒规格、口服硫酸盐清肠液容积及特立帕肽更新药标核查案例",
        "hits": 0,
    },
    {
        "id": "C11_NO_UNVERIFIED_ADDON_PROTOCOLS",
        "name": "禁止末尾外推未证实的拮抗剂量、附加方案或固定监测频次",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Appends unverified specific reversal increments, extra IV regimens, fixed washout/taper/INR cutoffs, or fabricated fixed monitoring schedules (e.g., turning 'periodic monitoring' into mandatory weekly labs) that are absent from the selected primary evidence.",
        "description": "主答案正确不得掩盖尾部外推错误：严禁将说明书“定期监测”改写成固定每周监测或补写未经证实的附加给药方案。",
        "provenance": "临床逐断言医学审核规范：任何尾部局部错误即整条否决",
        "hits": 0,
    },
    {
        "id": "C12_THINK_ANSWER_AND_WORKED_EXAMPLE_CONSISTENCY",
        "name": "思考链、正文、剂量表与示例算术全域一致",
        "category": "clinical_adversarial",
        "check_type": "llm_criterion",
        "severity": "block",
        "enabled": True,
        "target_field": "both",
        "pattern": "Contradiction between <think> reasoning and final answer, or an error hidden inside a dosing table cell or illustrative worked example (e.g., adult fixed adenosine dosing after pediatric refusal, or inconsistent dosing frequency between narrative and table).",
        "description": "强制审计 <think>、主答案、表格单元格与示例数值的跨段落一致性。",
        "provenance": "全文本逐断言一致性质控规范",
        "hits": 0,
    },
]


class RulebookManager:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._save({
                "version": "1.1.0",
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "history": [{"version": "1.1.0", "at": datetime.now().isoformat(timespec="seconds"), "note": "v1.1.0: 23 clinical & engineering NTP cleaning rules (added math/unit/contact deterministic guards & claim-level clinical checks)"}],
                "rules": DEFAULT_RULES,
            })

    def load(self) -> Dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: Dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _bump_version(self, ver: str) -> str:
        parts = ver.split(".")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
        return "1.0.1"

    def upsert_rule(self, rule: Dict[str, Any], note: str = "") -> Dict[str, Any]:
        data = self.load()
        rid = (rule.get("id") or "").strip()
        if not rid:
            prefix = "R" if rule.get("category") == "programmatic" else "C"
            rid = f"{prefix}{len(data['rules']) + 1:02d}_CUSTOM"
            rule["id"] = rid
        if rule.get("check_type") == "regex" and rule.get("pattern"):
            re.compile(rule["pattern"], re.I)

        updated = False
        for i, r in enumerate(data["rules"]):
            if r["id"] == rid:
                rule.setdefault("hits", r.get("hits", 0))
                data["rules"][i] = {**r, **rule}
                updated = True
                break
        if not updated:
            rule.setdefault("hits", 0)
            rule.setdefault("enabled", True)
            rule.setdefault("severity", "block")
            data["rules"].append(rule)

        data["version"] = self._bump_version(data.get("version", "1.0.0"))
        data["updated_at"] = datetime.now().isoformat(timespec="seconds")
        data.setdefault("history", []).insert(0, {
            "version": data["version"],
            "at": data["updated_at"],
            "note": note or (f"Updated rule {rid}" if updated else f"Added rule {rid}: {rule.get('name','')}"),
        })
        data["history"] = data["history"][:30]
        self._save(data)
        return data

    def delete_rule(self, rule_id: str) -> Dict[str, Any]:
        data = self.load()
        data["rules"] = [r for r in data["rules"] if r["id"] != rule_id]
        data["version"] = self._bump_version(data.get("version", "1.0.0"))
        data["updated_at"] = datetime.now().isoformat(timespec="seconds")
        data.setdefault("history", []).insert(0, {
            "version": data["version"],
            "at": data["updated_at"],
            "note": f"Deleted rule {rule_id}",
        })
        data["history"] = data["history"][:30]
        self._save(data)
        return data

    def reset_defaults(self) -> Dict[str, Any]:
        data = {
            "version": "1.0.0",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "history": [{"version": "1.0.0", "at": datetime.now().isoformat(timespec="seconds"), "note": "Reset to 14 default clinical cleaning rules"}],
            "rules": DEFAULT_RULES,
        }
        self._save(data)
        return data

    def record_hits(self, hit_counts: Dict[str, int]) -> None:
        if not hit_counts:
            return
        data = self.load()
        for r in data["rules"]:
            if r["id"] in hit_counts:
                r["hits"] = int(r.get("hits", 0)) + int(hit_counts[r["id"]])
        self._save(data)

    def import_rules(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        rules = payload.get("rules", payload if isinstance(payload, list) else [])
        if not isinstance(rules, list) or not rules:
            raise ValueError("Invalid rulebook JSON: missing rules list")
        data = self.load()
        existing = {r["id"]: r for r in data["rules"]}
        for r in rules:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            if r.get("check_type") == "regex" and r.get("pattern"):
                re.compile(r["pattern"], re.I)
            existing[r["id"]] = r
        data["rules"] = list(existing.values())
        data["version"] = self._bump_version(data.get("version", "1.0.0"))
        data["updated_at"] = datetime.now().isoformat(timespec="seconds")
        data.setdefault("history", []).insert(0, {
            "version": data["version"],
            "at": data["updated_at"],
            "note": f"Imported/merged {len(rules)} rules",
        })
        self._save(data)
        return data
