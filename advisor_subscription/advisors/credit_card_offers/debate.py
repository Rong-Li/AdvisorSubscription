"""Two-agent research, cross-critique, and consensus synthesis pipeline for credit card deals."""

import logging
from concurrent.futures import ThreadPoolExecutor

from advisor_subscription.core.llm.base import LLMProvider, ToolSpec
from advisor_subscription.core.runner import SkillRunner

logger = logging.getLogger(__name__)

_RESEARCH_MAX_TURNS = 8
_CRITIQUE_MAX_TURNS = 1
_SYNTHESIS_MAX_TURNS = 1

_POINTS_ANALYST_ROLE = (
    '你是两位辩论顾问中的【顾问 A：积分与旅行价值分析师】。\n'
    '你的任务是独立调研当月加拿大信用卡市场，重点发掘高价值航司/可转点积分（Aeroplan、Avion points、'
    'Amex Membership Rewards、Asia Miles、Avios）、酒店积分（Marriott Bonvoy）以及处于历史新高/高于常规的旅行好卡。\n'
    '硬性要求：\n'
    '1. 严禁包含任何 Scotiabank 或 Tangerine 信用卡。\n'
    '2. 必须专门核查长期关注卡 CIBC Aventura Visa Infinite 的当前奖励、年费/FYF、返现与历史常规水平（45k + FYF）对比。\n'
    '3. 可额外最多用 1 次 web_search 顺带收集最多 3 条无需 direct deposit 的加拿大非信用卡神单。\n'
    '4. 输出结构化中文调研备忘（无需 JSON），列出你的 3–6 张候选神卡（含具体数字、消费要求、年费、返现、历史对比、来源 URL）、'
    'CIBC Aventura Visa Infinite 核查结论，以及非信用卡神单（如有）。'
)

_NET_VALUE_SKEPTIC_ROLE = (
    '你是两位辩论顾问中的【顾问 B：返现与首年净值毒舌审查官】。\n'
    '你的任务是独立调研当月加拿大信用卡市场及第三方现金返现（Great Canadian Rebates、FlyerFunds、GeniusCash），'
    '用最苛刻的眼光筛选真正首年净值突出的卡片，并揭穿“营销虚高”的陷阱卡。\n'
    '硬性要求：\n'
    '1. 严禁包含任何 Scotiabank 或 Tangerine 信用卡。\n'
    '2. 重点核算保守首年净值（积分保守估值 + 第三方现金返现 - 实付年费），严打 Year-2 续卡陷阱、$12,000–$20,000+ 超高消费、'
    '按月挤牙膏消费及高损耗 coupon book 抵扣。\n'
    '3. 必须独立核查长期关注卡 CIBC Aventura Visa Infinite 的当前奖励、年费/FYF、第三方返现与历史常规水平对比。\n'
    '4. 输出结构化中文审查备忘（无需 JSON），列出你认可的真正出彩候选卡（宁缺毋滥，3–5 张即可）、应淘汰的虚高陷阱卡名单及理由、'
    '以及 CIBC Aventura Visa Infinite 的核查结论（含来源 URL）。'
)


def _build_research_prompt(target_month: str, tz_name: str, role_focus: str) -> str:
    return (
        f'当前目标月份：{target_month}（时区: {tz_name}）。\n'
        f'{role_focus}\n'
        '请批量调用 web_search 和 extract_page 核验最新数据后再给出你的独立候选清单，严禁编造数字或 URL。'
    )


def _build_critique_prompt(
    *,
    target_month: str,
    critic_label: str,
    own_brief: str,
    partner_label: str,
    partner_brief: str,
    critique_focus: str,
) -> str:
    return (
        f'当前目标月份：{target_month}。你是 {critic_label}。\n'
        f'{critique_focus}\n\n'
        f'=== 你自己的候选清单 ===\n{own_brief}\n\n'
        f'=== {partner_label} 的候选清单 ===\n{partner_brief}\n\n'
        '请简明犀利地完成交叉质询：\n'
        '1. 指出对方清单中应该淘汰或降权的卡片及具体理由；\n'
        '2. 指出对方遗漏但你坚持保留的真正 standout 卡片及理由；\n'
        '3. 对 CIBC Aventura Visa Infinite 是否高于历史常规水平给出明确一致意见；\n'
        '4. 给出你建议的最终 3–6 张排序草案。'
    )


def _build_synthesis_prompt(
    *,
    target_month: str,
    analyst_brief: str,
    skeptic_brief: str,
    skeptic_critique: str,
    analyst_critique: str,
) -> str:
    return (
        f'请根据两位顾问关于 {target_month} 加拿大信用卡市场的独立调研与交叉辩论结果，'
        '综合裁定并严格只输出最终的 CreditCardDealsReport JSON。\n\n'
        '硬性规则提醒：\n'
        '- 严禁包含任何 Scotiabank 或 Tangerine 信用卡。\n'
        '- 只保留两位顾问辩论后公认真正 standout 的 3–6 张卡片（Top 3 + 最多 3 张备选，宁缺毋滥；淘汰被识破的 Year-2 / 超高消费陷阱卡）。\n'
        '- watchlist_alerts 必须包含 CIBC Aventura Visa Infinite 的核查结果，但仅当确实高于历史常规（如 >45,000 分 + FYF 或罕见高额返现）时才设 is_elevated=true。\n'
        '- bonus_non_card_deals 保留最多 3 条无需 direct deposit 的非信用卡神单（没有则返回 []）。\n'
        '- 所有数字和 URL 必须来自下方已核验材料，严禁编造。\n\n'
        f'=== 顾问 A（积分与旅行价值分析师）调研 ===\n{analyst_brief}\n\n'
        f'=== 顾问 B（返现与首年净值审查官）调研 ===\n{skeptic_brief}\n\n'
        f'=== 顾问 B 对顾问 A 的质询 ===\n{skeptic_critique}\n\n'
        f'=== 顾问 A 对顾问 B 的质询 ===\n{analyst_critique}'
    )


def run_two_agent_debate(
    *,
    llm: LLMProvider,
    skill_markdown: str,
    tools: list[ToolSpec],
    target_month: str,
    tz_name: str,
) -> str:
    """Run parallel 2-agent research, parallel cross-critique, and final JSON consensus synthesis."""
    analyst_system = f'{skill_markdown}\n\n## 当前角色\n{_POINTS_ANALYST_ROLE}'
    skeptic_system = f'{skill_markdown}\n\n## 当前角色\n{_NET_VALUE_SKEPTIC_ROLE}'

    analyst_prompt = _build_research_prompt(
        target_month,
        tz_name,
        '重点挖掘高价值航空/酒店/可转点积分的历史新高或高位 offer（含 CIBC Aventura Visa Infinite 核查及最多 1 次非信用卡神单搜索）。',
    )
    skeptic_prompt = _build_research_prompt(
        target_month,
        tz_name,
        '重点核验第三方现金返现（GCR/FlyerFunds/GeniusCash）与真实首年净值，剔除 Year-2 续卡/高消费陷阱，并独立核查 CIBC Aventura Visa Infinite。',
    )

    logger.info('Starting credit_card_offers stage=research target_month=%s', target_month)
    with ThreadPoolExecutor(max_workers=2) as pool:
        analyst_future = pool.submit(
            SkillRunner(llm, max_turns=_RESEARCH_MAX_TURNS).run,
            analyst_system,
            analyst_prompt,
            tools,
        )
        skeptic_future = pool.submit(
            SkillRunner(llm, max_turns=_RESEARCH_MAX_TURNS).run,
            skeptic_system,
            skeptic_prompt,
            tools,
        )
        analyst_brief = analyst_future.result()
        skeptic_brief = skeptic_future.result()

    logger.info('Starting credit_card_offers stage=critique target_month=%s', target_month)
    skeptic_critique_prompt = _build_critique_prompt(
        target_month=target_month,
        critic_label='顾问 B（返现与首年净值毒舌审查官）',
        own_brief=skeptic_brief,
        partner_label='顾问 A（积分与旅行价值分析师）',
        partner_brief=analyst_brief,
        critique_focus='重点揭穿对方清单里的 Year-2 续卡陷阱、虚高消费门槛、未免高年费或低净值卡片，并捍卫真正高 ROI 的返现/首年免年费好卡。',
    )
    analyst_critique_prompt = _build_critique_prompt(
        target_month=target_month,
        critic_label='顾问 A（积分与旅行价值分析师）',
        own_brief=analyst_brief,
        partner_label='顾问 B（返现与首年净值审查官）',
        partner_brief=skeptic_brief,
        critique_focus='重点指出对方是否低估了高价值可转点积分（如 Avion/Aeroplan/Amex MR）的历史高位优势，同时坦诚接受对方指出的真实陷阱。',
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        skeptic_critique_future = pool.submit(
            SkillRunner(llm, max_turns=_CRITIQUE_MAX_TURNS).run,
            skeptic_system,
            skeptic_critique_prompt,
            [],
        )
        analyst_critique_future = pool.submit(
            SkillRunner(llm, max_turns=_CRITIQUE_MAX_TURNS).run,
            analyst_system,
            analyst_critique_prompt,
            [],
        )
        skeptic_critique = skeptic_critique_future.result()
        analyst_critique = analyst_critique_future.result()

    logger.info('Starting credit_card_offers stage=synthesis target_month=%s', target_month)
    synthesis_prompt = _build_synthesis_prompt(
        target_month=target_month,
        analyst_brief=analyst_brief,
        skeptic_brief=skeptic_brief,
        skeptic_critique=skeptic_critique,
        analyst_critique=analyst_critique,
    )
    return SkillRunner(llm, max_turns=_SYNTHESIS_MAX_TURNS).run(skill_markdown, synthesis_prompt, [])
