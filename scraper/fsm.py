#!/usr/bin/env python3
"""
金融事件槽位有限状态机 (Financial Slot-Filling FSM)
用于从基金公告、交易通知和披露原件中确定性解析申购政策、渠道额度与生效状态。

架构特点：
1. 原子子句隔离（Clause-by-Clause Semantic Isolation）：消除长文本跨句污染与贪婪匹配
2. 渠道状态机（Channel FSM）：严格区分 DIRECT（直销）、AGENCY（代销）与 ALL（全渠道）
3. 份额槽位绑定（Share-Class Slot Binding）：支持 A/C/D/E/I 份额与基金代码专属匹配
4. 动作状态转移（Action Transition）：SUSPEND、RESUME、ADJUST（目标值提取）、RESTRICT
"""
import re
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


@dataclass
class FSMClause:
    text: str
    channel: str           # 'DIRECT', 'AGENCY', 'ALL'
    share_class: Optional[str] = None  # 'A', 'C', 'D', 'E', 'I', None
    fund_code: Optional[str] = None
    fund_codes: List[str] = field(default_factory=list)
    share_classes: List[str] = field(default_factory=list)
    action: Optional[str] = None       # 'SUSPEND', 'RESUME', 'ADJUST', 'RESTRICT', 'NOT_OFFERED'
    quota: Optional[int] = None
    raw_quota_str: Optional[str] = None
    is_cancel_limit: bool = False


@dataclass
class FSMResult:
    direct_daily_limit: Optional[int] = None
    direct_limit_status: Optional[str] = None
    agency_daily_limit: Optional[int] = None
    agency_limit_status: Optional[str] = None
    event_type: str = 'UNKNOWN'
    quota_sharing: Optional[str] = None  # 'SHARED', 'INDEPENDENT', 'NONE'
    quota_shared_desc: Optional[str] = None
    announcement_id: Optional[str] = None
    is_direct_explicit: bool = False
    is_agency_explicit: bool = False
    clauses: List[FSMClause] = field(default_factory=list)


class FinancialEventFSM:
    """金融事件槽位填充有限状态机"""

    # 标点符号与列表分句符（保留行内标号，仅在换行或空白后的列表标号切分，避免中句破坏）
    CLAUSE_SPLIT_REGEX = re.compile(
        r'[。\n；;\r]+|(?:(?<=[\n\r\s])[（(][0-9一二三四1234][)）])'
    )

    # 调整模式：由 X 元调整为 Y 元 -> 捕获目标 Y
    ADJUST_REGEX = re.compile(
        r'由\D{0,15}?([0-9,]+(?:\.\d+)?)\s*元.*?(?:调整为|上调至|下调至|调整至)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*元'
    )

    # 限额模式：支持不超过/上限/限额为/高于X元限制/单笔X元以上暂停等全语系
    RESTRICT_REGEX = re.compile(
        r'(?:不超过|不得超(?:过)?|限额(?:仍)?为?|上限为?|限制(?:申购)?(?:金额)?(?:仍)?(?:调整)?为?|限制金额|均应不超过|限制为)'
        r'(?:\s*[(（]单位[：:]\s*(?:人民币)?元[)）])?\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)(?![0-9,\.]*\s*[亿万])\s*(?:元|元人民币)?|'
        r'(?:高于|超过|大于)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)(?![0-9,\.]*\s*[亿万])\s*(?:元|元人民币)?.*?(?:进行限制|有权(?:部分或全部)?拒绝|予以拒绝|有权不予确认|不予确认)|'
        r'单笔(?:金额)?\s*([0-9,]+(?:\.\d+)?)(?![0-9,\.]*\s*[亿万])\s*元以上.*?(?:暂停|限制)'
    )

    # 暂停申购（支持中间包含平台/机构描述，排除“暂停大额申购”）
    SUSPEND_REGEX = re.compile(
        r'暂停(?:\S{0,35}?)?(?<!大额)申购|停止(?:\S{0,35}?)?(?:办理)?申购|暂停办理(?:\S{0,35}?)?(?<!大额)申购'
    )

    # 显式取消限额/恢复大额模式（区别于泛化的“恢复申购”表头/导语）
    CANCEL_LIMIT_REGEX = re.compile(
        r'取消[^。；;\n]{0,30}?(?:限额|上限|限制|大额申购)|恢复(?:办理)?大额'
    )

    # 恢复申购
    RESUME_REGEX = re.compile(
        r'恢复办理|恢复(?:正常)?申购|恢复(?:办理)?大额|取消[^。；;\n]{0,30}?(?:限额|上限|限制|大额申购)'
    )

    # 渠道未开通/暂不上线模式 (如: 暂不上线直销机构、未开通直销业务、不通过直销机构销售等)
    NOT_OFFERED_DIRECT_REGEX = re.compile(
        r'(?:暂不上线|暂不通过|暂不开通|未开通|不通过|不开放|未上线|不开展)(?:\S{0,15}?)?(?:直销(?:机构|渠道|平台|系统|柜台)?|本公司直销)|'
        r'直销(?:机构|渠道|平台|系统|柜台)?(?:\S{0,15}?)?(?:暂不上线|暂不开通|未开通|不销售|不开放|暂不办理|未开放)'
    )
    NOT_OFFERED_AGENCY_REGEX = re.compile(
        r'(?:尚未开通|未开通|暂不开通|暂不上线)(?:\S{0,15}?)?代销|代销(?:机构|渠道)?(?:\S{0,15}?)?(?:暂不上线|暂不开通|未开通)'
    )

    # 额度合并与共享识别模式 (A/C等份额共享额度 vs 独立计算)
    COMBINED_QUOTA_REGEX = re.compile(
        r'(?<!不)合并计算|合计不超过|合并进行限制|各份额合并|份额合并|各类别基金份额合并|两类份额合并'
    )
    SEPARATE_QUOTA_REGEX = re.compile(
        r'不合并(?:计算)?|不同份额分别计算|各类份额单独计算|分别计算|各份额独立|单独计算'
    )

    @classmethod
    def parse_announcement(
        cls,
        content: str,
        title: str = '',
        fund_code: Optional[str] = None,
        share_class: Optional[str] = None,
        ann_id: Optional[str] = None
    ) -> FSMResult:
        result = FSMResult(announcement_id=ann_id)
        if not content and not title:
            return result

        # 1. 标题预处理与状态快速判定（严格排除“恢复申购+限制大额”等复合限额公告，避免误判为无限额开放）
        title_clean = re.sub(r'\s+', '', title or '')
        has_title_restriction = (
            any(k in title_clean for k in ['限制大额', '暂停大额', '限制申购', '调整大额', '金额限制'])
            or ('限额' in title_clean and '取消' not in title_clean)
        )
        if ('恢复' in title_clean or '取消' in title_clean) and not has_title_restriction:
            if '代销' in title_clean and '直销' not in title_clean:
                result.agency_limit_status = '开放申购'
                result.agency_daily_limit = None
            else:
                result.direct_limit_status = '开放申购'
                result.direct_daily_limit = None
                result.event_type = 'RESUME'

        # 2. 正文清理与分句切分
        text_raw_clean = re.sub(r'<[^>]+>', ' ', content or '')
        # 保留冒号后的段落换行，以及表格行（交易代码/该分级基金是否）后的换行，避免表格所有代码混入正文首条分份额条款
        text_clean = re.sub(
            r'(?<![。；;！!？?：:])\s*[\r\n]+\s*(?![0-9一二三四1234][、\.（(]|下属分级基金|该分级基金|本基金[A-Z])',
            ' ',
            text_raw_clean
        )
        # 兼容表格行末尾无标点直接衔接正文：在“下属分级基金/该分级基金”所在行与后续正文之间补断行
        text_clean = re.sub(r'((?:下属分级基金|该分级基金)[^\n]*?(?:[0-9]{6}|[是否\-]))\s+(?=[^\s0-9是否\-])', r'\1\n', text_clean)
        # 兼容单行文本中“具体措施如下：/调整如下：”引导的分份额条款，防止跨句污染
        text_clean = re.sub(r'((?:具体)?(?:措施|规则|事项|调整|限制|内容|方案)如下[：:])', r'\1\n', text_clean)
        clauses_raw = cls.CLAUSE_SPLIT_REGEX.split(text_clean)

        parsed_clauses: List[FSMClause] = []

        for raw_cl in clauses_raw:
            cl = re.sub(r'^[（(][0-9一二三四1234][)）]\s*', '', raw_cl)
            cl = re.sub(r'^[0-9一二三四1234][、\.]\s*', '', cl)
            cl = re.sub(r'\s+', '', cl)
            if not cl or len(cl) < 3:
                continue

            # 渠道分类
            has_direct = any(k in cl for k in ['直销', '直销柜台', '网上直销', '电子交易平台', '直销电子平台'])
            has_agency = any(k in cl for k in ['代销', '代销机构', '第三方销售', '代销渠道'])
            if has_direct and not has_agency:
                channel = 'DIRECT'
            elif has_agency and not has_direct:
                channel = 'AGENCY'
            elif has_direct and has_agency:
                channel = 'DIRECT_AND_AGENCY'
            else:
                channel = 'ALL'

            # 代码识别（支持多代码）
            cl_codes = re.findall(r'([0-9]{6})', cl)
            cl_code = fund_code if (fund_code and fund_code in cl_codes) else (cl_codes[0] if cl_codes else None)

            # 份额识别（支持任意 [A-Z] 份额及 A、C类 / A/C类 组合写法，杜绝 T类 跨类污染及漏检前置份额）
            cl_classes = []
            for grp in re.findall(r'(?<![A-Za-z])([A-Z](?:\s*[、/，,和及与]\s*[A-Z])*)\s*(?:类|份额|端)', cl):
                for sc in re.findall(r'[A-Z]', grp):
                    if sc not in cl_classes:
                        cl_classes.append(sc)
            cl_class = share_class if (share_class and share_class in cl_classes) else (cl_classes[0] if cl_classes else None)

            # 动作识别与槽位提取
            action = None
            quota = None
            is_cancel_limit = False

            # (a) 检查是否未开通/暂不上线渠道
            if cls.NOT_OFFERED_DIRECT_REGEX.search(cl):
                action = 'NOT_OFFERED'
                quota = 0
                channel = 'DIRECT'
            elif cls.NOT_OFFERED_AGENCY_REGEX.search(cl):
                action = 'NOT_OFFERED'
                quota = 0
                channel = 'AGENCY'
            # (b) 检查是否为“由 X 调整为 Y”
            elif cls.ADJUST_REGEX.search(cl):
                m_adj = cls.ADJUST_REGEX.search(cl)
                action = 'ADJUST'
                quota = int(float(m_adj.group(2).replace(',', '')))
            # (c) 检查是否暂停申购（严格排除大额申购限制，含“暂停大额”及“暂停（大额）”）
            elif cls.SUSPEND_REGEX.search(cl) and '大额' not in cl:
                action = 'SUSPEND'
                quota = 0
            # (d) 检查限额（优先于恢复申购，避免“恢复申购并限制大额100元”复合句被误判为无限额开放）
            elif cls.RESTRICT_REGEX.search(cl) and not cls.CANCEL_LIMIT_REGEX.search(cl) and not ('取消' in cl and any(k in cl for k in ['限额', '上限', '大额', '限制'])):
                m_res = cls.RESTRICT_REGEX.search(cl)
                action = 'RESTRICT'
                val = m_res.group(1) or m_res.group(2) or m_res.group(3)
                quota = int(float(val.replace(',', '')))
            # (e) 检查是否恢复申购（排除“恢复大额申购的具体时间另行公告”等预告句及含“限制大额/暂停大额”的复合标题/表头句）
            elif cls.RESUME_REGEX.search(cl) and '另行公告' not in cl and (
                cls.CANCEL_LIMIT_REGEX.search(cl)
                or not any(k in cl for k in ['限制大额', '暂停大额', '限制申购', '金额限制'])
            ):
                action = 'RESUME'
                quota = None
                is_cancel_limit = bool(cls.CANCEL_LIMIT_REGEX.search(cl))

            parsed_clauses.append(FSMClause(
                text=cl,
                channel=channel,
                share_class=cl_class,
                fund_code=cl_code,
                fund_codes=cl_codes,
                share_classes=cl_classes,
                action=action,
                quota=quota,
                is_cancel_limit=is_cancel_limit
            ))

        # 结构化分级基金表格解析（如天弘代码与暂停/恢复业务映射表，使用保留原始换行的 text_raw_clean）
        lines = [l.strip() for l in text_raw_clean.splitlines() if l.strip()]
        for i, line in enumerate(lines):
            line_codes = re.findall(r'([0-9]{6})', line)
            if len(line_codes) >= 2:
                for j in range(i + 1, min(i + 6, len(lines))):
                    flag_line = lines[j]
                    flags = re.findall(r'([是否])', flag_line)
                    if len(flags) == len(line_codes):
                        if '大额' in flag_line or '大额' in title_clean:
                            continue
                        is_susp = '暂停' in flag_line and '暂停大额' not in flag_line
                        is_resume = ('恢复' in flag_line or '开放' in flag_line) and '恢复大额' not in flag_line
                        for cd, flg in zip(line_codes, flags):
                            act = None
                            q = None
                            if is_susp:
                                act = 'SUSPEND' if flg == '是' else 'RESUME'
                                q = 0 if flg == '是' else None
                            elif is_resume:
                                act = 'RESUME' if flg == '是' else 'SUSPEND'
                                q = None if flg == '是' else 0
                            if act:
                                parsed_clauses.append(FSMClause(
                                    text=f"表格项:{cd}_{act}",
                                    channel='ALL',
                                    fund_code=cd,
                                    fund_codes=[cd],
                                    action=act,
                                    quota=q
                                ))
                        break

        result.clauses = parsed_clauses

        # 3. 槽位消解 (Slot Resolution)
        # 优先级：代码匹配 (Priority 1) > 份额匹配 (Priority 2) > 全局通用 (Priority 3)
        target_sc = share_class.upper() if share_class else None
        target_cd = fund_code if fund_code else None

        def _resolve(allowed_channels):
            p1_code_match = None
            p2_class_match = None
            p3_general = None

            def _should_replace(existing, candidate):
                if existing is None:
                    return True
                # 显式取消限额/恢复大额申购优先于同层级的历史背景限额或泛化恢复
                if candidate.action == 'RESUME' and candidate.is_cancel_limit and not (existing.action == 'RESUME' and existing.is_cancel_limit):
                    return True
                # 具体限额/调整/暂停/未开通动作优先于泛化的“恢复申购”表述（如标题/表头“是否恢复申购=是”+正文限额）
                if existing.action == 'RESUME' and not existing.is_cancel_limit and candidate.action != 'RESUME':
                    return True
                return False

            for c in parsed_clauses:
                if c.channel in allowed_channels and c.action:
                    if target_cd and (c.fund_code == target_cd or target_cd in c.fund_codes):
                        if not (target_sc and c.share_classes and target_sc not in c.share_classes):
                            if _should_replace(p1_code_match, c):
                                p1_code_match = c
                    elif target_sc and (c.share_class == target_sc or target_sc in c.share_classes):
                        if not c.fund_codes or (target_cd and target_cd in c.fund_codes):
                            if _should_replace(p2_class_match, c):
                                p2_class_match = c
                    elif not c.fund_codes and not c.share_classes:
                        if _should_replace(p3_general, c):
                            p3_general = c

            match_c = p1_code_match or p2_class_match or p3_general
            # 仅当高优先级命中的是泛化表头/表格的 RESUME（非显式取消限额），而正文同份额或全局明确规定了数值限额（RESTRICT/ADJUST），
            # 才以正文数值限额为准（如标题仅写“恢复申购”，正文第2条规定 A/C 限5元、F 限200元）
            if match_c and match_c.action == 'RESUME' and not match_c.is_cancel_limit:
                for fallback_c in (p2_class_match, p3_general):
                    if fallback_c and fallback_c.action in ('RESTRICT', 'ADJUST'):
                        match_c = fallback_c
                        break

            is_channel_specific = bool(match_c and match_c.channel in ('DIRECT', 'AGENCY', 'DIRECT_AND_AGENCY'))
            is_explicit = is_channel_specific and ((match_c is p1_code_match) or (match_c is p2_class_match))
            return match_c, is_explicit

        def resolve_channel_candidate(channels):
            specific_channels = tuple(ch for ch in channels if ch != 'ALL')
            if specific_channels:
                cand, explicit = _resolve(specific_channels)
                if cand:
                    return cand, explicit
            return _resolve(channels)

        direct_candidate, is_direct_explicit = resolve_channel_candidate(('DIRECT', 'DIRECT_AND_AGENCY', 'ALL'))
        agency_candidate, is_agency_explicit = resolve_channel_candidate(('AGENCY', 'DIRECT_AND_AGENCY', 'ALL'))

        result.is_direct_explicit = is_direct_explicit
        result.is_agency_explicit = is_agency_explicit

        if direct_candidate:
            if direct_candidate.action == 'NOT_OFFERED':
                result.direct_daily_limit = 0
                result.direct_limit_status = '未开通直销'
                result.event_type = 'NOT_OFFERED'
            elif direct_candidate.action == 'SUSPEND':
                result.direct_daily_limit = 0
                result.direct_limit_status = '暂停申购'
                result.event_type = 'SUSPEND'
            elif direct_candidate.action == 'RESUME':
                result.direct_daily_limit = None
                result.direct_limit_status = '开放申购'
                result.event_type = 'RESUME'
            elif direct_candidate.action in ('ADJUST', 'RESTRICT') and direct_candidate.quota is not None:
                result.direct_daily_limit = direct_candidate.quota
                result.direct_limit_status = f'限{direct_candidate.quota}元/日'
                result.event_type = direct_candidate.action

        if agency_candidate:
            if agency_candidate.action == 'NOT_OFFERED':
                result.agency_daily_limit = 0
                result.agency_limit_status = '未开通代销'
            elif agency_candidate.action == 'SUSPEND':
                result.agency_daily_limit = 0
                result.agency_limit_status = '暂停申购'
                if result.event_type == 'UNKNOWN':
                    result.event_type = 'SUSPEND'
            elif agency_candidate.action == 'RESUME':
                result.agency_daily_limit = None
                result.agency_limit_status = '开放申购'
                if result.event_type == 'UNKNOWN':
                    result.event_type = 'RESUME'
            elif agency_candidate.action in ('ADJUST', 'RESTRICT') and agency_candidate.quota is not None:
                result.agency_daily_limit = agency_candidate.quota
                result.agency_limit_status = f'限{agency_candidate.quota}元/日'
                if result.event_type == 'UNKNOWN':
                    result.event_type = agency_candidate.action

        # 判定份额间额度共享属性 (Shared Quota vs Independent Quota)
        if cls.SEPARATE_QUOTA_REGEX.search(content):
            result.quota_sharing = 'INDEPENDENT'
            result.quota_shared_desc = '各份额独立计算单日限额（不合并）'
        elif cls.COMBINED_QUOTA_REGEX.search(content):
            result.quota_sharing = 'SHARED'
            result.quota_shared_desc = '本基金多类份额共享单日限额，合并计算'

        return result
