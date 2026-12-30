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
        r'不合并(?:计算)?|不同份额分别计算|各类份额单独计算|分别计算|各份额独立|单独计算|单个份额(?:类别)?'
    )

    @classmethod
    def _extract_clause_semantics(cls, cl: str):
        """从单条无空白子句中提取渠道、动作、限额数值及取消限额标记"""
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

        return channel, action, quota, is_cancel_limit

    @classmethod
    def _parse_row_based_fund_table(cls, raw_lines: List[str]):
        """
        解析“每行一只基金代码”的纵向多基金限制规则表（如摩根旗下多基金统一调整公告），
        支持单行内规则（如 `1 019305 摩根标普500...C 暂停申购`）以及 PDF 垂直居中排版导致的
        多行上下拆分渠道规则（如上一行 `代销机构：限额 1 元`、中间行 `019172 ... A`、下一行 `直销机构：暂停申购`）。
        返回: (table_clauses, consumed_line_indices)
        """
        code_re = re.compile(r'(?<!\d)(\d{6})(?!\d)')
        row_start_re = re.compile(r'^\s*(?:\d{1,2}\s+)?\d{6}\b')
        fund_kw_re = re.compile(r'QDII|指数|基金|联接|股票|ETF|人民币|美元|美钞|美汇')
        exclude_row_re = re.compile(r'基金主代码|客服电话|咨询电话|400-|邮编|传真')
        header_or_section_re = re.compile(r'^(?:序号|份额代码|基金代码|交易代码|限制规则|下属分级|该分级|一、|二、|三、|四、|注[：:]|风险提示|特此公告)')

        non_empty = [(idx, ln.strip()) for idx, ln in enumerate(raw_lines) if ln.strip()]
        if not non_empty:
            return [], set()

        # 1. 定位所有“单代码表格行”
        code_rows = []  # list of (pos_in_non_empty, orig_idx, text, code, inline_sem)
        for pos, (orig_idx, txt) in enumerate(non_empty):
            if len(txt) > 120 or '。' in txt or exclude_row_re.search(txt):
                continue
            codes = code_re.findall(txt)
            if len(codes) != 1:
                continue
            if not (row_start_re.match(txt) or fund_kw_re.search(txt)):
                continue
            sem = cls._extract_clause_semantics(re.sub(r'\s+', '', txt))
            code_rows.append((pos, orig_idx, txt, codes[0], sem))

        if len(code_rows) < 2:
            return [], set()

        def _orphan_rule_sem(txt: str):
            if not txt or len(txt) > 80 or '。' in txt:
                return None
            if code_re.search(txt) or header_or_section_re.match(txt):
                return None
            sem = cls._extract_clause_semantics(re.sub(r'\s+', '', txt))
            return sem if sem[1] is not None else None

        table_clauses: List[FSMClause] = []
        claimed_pos = set()
        consumed_orig_indices = set()

        # 2. 优先处理行内无规则的代码行（PDF 垂直居中拆分：规则分布在紧邻上下行）
        row_has_inline = [r[4][1] is not None for r in code_rows]
        for r_i, (pos, orig_idx, txt, cd, sem) in enumerate(code_rows):
            if row_has_inline[r_i]:
                continue
            prev_pos = code_rows[r_i - 1][0] if r_i > 0 else -1
            next_pos = code_rows[r_i + 1][0] if r_i + 1 < len(code_rows) else len(non_empty)
            next_lacks_inline = (r_i + 1 < len(code_rows)) and (not row_has_inline[r_i + 1])

            attached = []
            # 向上认领紧邻的未归属纯规则行
            k = pos - 1
            while k > prev_pos and k not in claimed_pos:
                o_sem = _orphan_rule_sem(non_empty[k][1])
                if o_sem is None:
                    break
                attached.append((k, non_empty[k][0], non_empty[k][1], o_sem))
                k -= 1
            attached.reverse()

            # 向下认领紧邻的未归属纯规则行（若下一代码行同样缺少行内规则，预留其紧邻上方一行）
            seen_channels = {a[3][0] for a in attached}
            k = pos + 1
            while k < next_pos and k not in claimed_pos:
                o_sem = _orphan_rule_sem(non_empty[k][1])
                if o_sem is None:
                    break
                if next_lacks_inline and k == next_pos - 1 and attached:
                    break
                if o_sem[0] in seen_channels and next_lacks_inline:
                    break
                attached.append((k, non_empty[k][0], non_empty[k][1], o_sem))
                seen_channels.add(o_sem[0])
                k += 1

            if attached:
                consumed_orig_indices.add(orig_idx)
                for a_pos, a_orig_idx, a_txt, (ch, act, q, is_cancel) in attached:
                    claimed_pos.add(a_pos)
                    consumed_orig_indices.add(a_orig_idx)
                    a_txt_compact = re.sub(r'\s+', '', a_txt)
                    table_clauses.append(FSMClause(
                        text=f"多基金表:{cd}:{a_txt_compact}",
                        channel=ch,
                        fund_code=cd,
                        fund_codes=[cd],
                        action=act,
                        quota=q,
                        is_cancel_limit=is_cancel
                    ))

        # 3. 处理行内自带规则的代码行（及可能紧随其后的异渠道补充行）
        for r_i, (pos, orig_idx, txt, cd, (ch, act, q, is_cancel)) in enumerate(code_rows):
            if not row_has_inline[r_i]:
                continue
            consumed_orig_indices.add(orig_idx)
            txt_compact = re.sub(r'\s+', '', txt)
            table_clauses.append(FSMClause(
                text=f"多基金表:{cd}:{txt_compact}",
                channel=ch,
                fund_code=cd,
                fund_codes=[cd],
                action=act,
                quota=q,
                is_cancel_limit=is_cancel
            ))

            next_pos = code_rows[r_i + 1][0] if r_i + 1 < len(code_rows) else len(non_empty)
            next_lacks_inline = (r_i + 1 < len(code_rows)) and (not row_has_inline[r_i + 1])
            seen_channels = {ch}
            k = pos + 1
            while k < next_pos and k not in claimed_pos:
                if next_lacks_inline and k == next_pos - 1:
                    break
                o_sem = _orphan_rule_sem(non_empty[k][1])
                if o_sem is None or o_sem[0] == 'ALL' or o_sem[0] in seen_channels:
                    break
                claimed_pos.add(k)
                consumed_orig_indices.add(non_empty[k][0])
                seen_channels.add(o_sem[0])
                next_txt_compact = re.sub(r'\s+', '', non_empty[k][1])
                table_clauses.append(FSMClause(
                    text=f"多基金表:{cd}:{next_txt_compact}",
                    channel=o_sem[0],
                    fund_code=cd,
                    fund_codes=[cd],
                    action=o_sem[1],
                    quota=o_sem[2],
                    is_cancel_limit=o_sem[3]
                ))
                k += 1

        return table_clauses, consumed_orig_indices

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

        # 2a. 优先解析纵向多基金限制规则表（每行一只基金代码），提取后剥离已消费表格行，杜绝多基金规则跨行串扰
        raw_lines = text_raw_clean.splitlines()
        row_table_clauses, consumed_table_lines = cls._parse_row_based_fund_table(raw_lines)
        prose_raw = '\n'.join(
            ln for idx, ln in enumerate(raw_lines) if idx not in consumed_table_lines
        ) if row_table_clauses else text_raw_clean

        # 保留冒号后的段落换行，以及表格行（交易代码/该分级基金是否）后的换行，避免表格所有代码混入正文首条分份额条款
        text_clean = re.sub(
            r'(?<![。；;！!？?：:])\s*[\r\n]+\s*(?![0-9一二三四1234][、\.（(]|下属分级基金|该分级基金|本基金[A-Z])',
            ' ',
            prose_raw
        )
        # 兼容表格行末尾无标点直接衔接正文：在“下属分级基金/该分级基金”所在行与后续正文之间补断行
        text_clean = re.sub(r'((?:下属分级基金|该分级基金)[^\n]*?(?:[0-9]{6}|[是否\-]))\s+(?=[^\s0-9是否\-])', r'\1\n', text_clean)
        # 兼容单行文本中“具体措施如下：/调整如下：”引导的分份额条款，防止跨句污染
        text_clean = re.sub(r'((?:具体)?(?:措施|规则|事项|调整|限制|内容|方案)如下[：:])', r'\1\n', text_clean)
        clauses_raw = []
        for seg in cls.CLAUSE_SPLIT_REGEX.split(text_clean):
            # 兼容同一句内逗号分隔的多份额独立限额（如“A类、C类、T类基金份额限额2元，I类基金份额限额40元”）
            sub_segs = re.split(
                r'(?<=[元止放消])[，,]\s*(?=(?:本基金)?[A-Z](?:\s*[、/和及与]\s*[A-Z])*\s*(?:类|份额|端))',
                seg
            )
            clauses_raw.extend(sub_segs)

        parsed_clauses: List[FSMClause] = list(row_table_clauses)

        # 结构化横向分级基金表格解析（代码行 + 是/否行 或 代码行 + 金额限制行）
        lines = [l.strip() for l in text_raw_clean.splitlines() if l.strip()]
        horiz_clauses: List[FSMClause] = []
        for i, line in enumerate(lines):
            line_codes = re.findall(r'(?<!\d)(\d{6})(?!\d)', line)
            if len(line_codes) >= 2:
                for j in range(i + 1, min(i + 6, len(lines))):
                    flag_line = lines[j]
                    # 分支 1：横向金额限制行（如 "该基金份额的限制金额  2 元  2 元  2 元  40 元"）
                    if any(k in flag_line for k in ('限制金额', '限制申购', '限额', '金额限制')):
                        amt_tokens = re.findall(r'([0-9,]+(?:\.\d+)?)\s*元|(?<=\s)(-)(?=\s|$)', flag_line)
                        if len(amt_tokens) == len(line_codes):
                            for cd, (num_str, dash_str) in zip(line_codes, amt_tokens):
                                if num_str:
                                    val = int(float(num_str.replace(',', '')))
                                    if val > 0:
                                        horiz_clauses.append(FSMClause(
                                            text=f"横向金额表:{cd}_限{val}元",
                                            channel='ALL',
                                            fund_code=cd,
                                            fund_codes=[cd],
                                            action='RESTRICT',
                                            quota=val
                                        ))
                            break
                    # 分支 2：横向是/否状态行（排除含大额限额的公告）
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
                                horiz_clauses.append(FSMClause(
                                    text=f"表格项:{cd}_{act}",
                                    channel='ALL',
                                    fund_code=cd,
                                    fund_codes=[cd],
                                    action=act,
                                    quota=q
                                ))
                        break
        parsed_clauses.extend(horiz_clauses)

        for raw_cl in clauses_raw:
            # 在清除空白前按数字边界提取 6 位基金代码，防止序号与代码拼接（如 "1 019305" -> "1019305"）
            cl_codes = re.findall(r'(?<!\d)(\d{6})(?!\d)', raw_cl)
            cl = re.sub(r'^[（(][0-9一二三四1234][)）]\s*', '', raw_cl)
            cl = re.sub(r'^[0-9一二三四1234][、\.]\s*', '', cl)
            cl = re.sub(r'\s+', '', cl)
            if not cl or len(cl) < 3:
                continue

            cl_code = fund_code if (fund_code and fund_code in cl_codes) else (cl_codes[0] if cl_codes else None)

            # 份额识别（支持任意 [A-Z] 份额及 A、C类 / A/C类 组合写法，杜绝 T类 跨类污染及漏检前置份额）
            cl_classes = []
            for grp in re.findall(r'(?<![A-Za-z])([A-Z](?:\s*[、/，,和及与]\s*[A-Z])*)\s*(?:类|份额|端)', cl):
                for sc in re.findall(r'[A-Z]', grp):
                    if sc not in cl_classes:
                        cl_classes.append(sc)
            cl_class = share_class if (share_class and share_class in cl_classes) else (cl_classes[0] if cl_classes else None)

            channel, action, quota, is_cancel_limit = cls._extract_clause_semantics(cl)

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
