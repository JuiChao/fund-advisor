#!/usr/bin/env python3
"""
金融事件槽位有限状态机 (FinancialEventFSM) 单元测试
测试分句切分、渠道隔离、份额槽位绑定、目标值提取与动作状态转移
"""
import unittest
import sys
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from scraper.fsm import FinancialEventFSM, FSMClause, FSMResult


class TestFinancialEventFSM(unittest.TestCase):
    """测试金融事件槽位有限状态机"""

    def test_wanjia_dual_quota(self):
        """测试万家基金双轨公告：代销10元，直销100元"""
        title = "关于万家纳斯达克100指数型发起式证券投资基金(QDII)调整大额申购限额的公告"
        content = (
            "为保护基金份额持有人利益，本基金自2026年9月29日起调整大额申购业务限额。"
            "投资者通过代销机构申购本基金A类及C类份额，单日单个基金账户累计申购金额不超过10元；"
            "投资者通过本公司直销柜台及网上直销平台申购本基金A类及C类份额，单日单个基金账户累计申购金额不超过100元。"
        )
        res_a = FinancialEventFSM.parse_announcement(content, title=title, fund_code='019441', share_class='A')
        self.assertEqual(res_a.direct_daily_limit, 100)
        self.assertEqual(res_a.direct_limit_status, '限100元/日')
        self.assertEqual(res_a.agency_daily_limit, 10)
        self.assertEqual(res_a.agency_limit_status, '限10元/日')

    def test_wanjia_soft_wrap_dual_quota_oct21(self):
        """测试万家基金2026-10-21真实公告：带换行折行干扰与独立计算，代销5元，直销100元"""
        title = "关于万家纳斯达克100指数型发起式证券投资基金(QDII)调整大额申购(含定期定额投资)业务金额限制的公告"
        content = (
            "（1）为保证基金的平稳运作，万家基金管理有限公司（以下简称“本公司” ）决定自2026年10月21\n\n"
            "  日起，万家纳斯达克100指数发起式（QDII）A类份额和C类份额代销渠道单日单个基金账户单笔或多笔\n\n"
            "  申购（含定期定额投资）累计金额限制调整为5元（不含5元）（A类、C类份额不合并计算）；直销渠道单\n\n"
            "  日单个基金账户单笔或多笔申购（含定期定额投资）累计金额限制仍为100元（不含100元）（A类、C类\n\n"
            "  份额不合并计算）。"
        )
        res_a = FinancialEventFSM.parse_announcement(content, title=title, fund_code='019441', share_class='A')
        self.assertEqual(res_a.direct_daily_limit, 100)
        self.assertEqual(res_a.direct_limit_status, '限100元/日')
        self.assertEqual(res_a.agency_daily_limit, 5)
        self.assertEqual(res_a.agency_limit_status, '限5元/日')
        self.assertEqual(res_a.quota_sharing, 'INDEPENDENT')

        res_c = FinancialEventFSM.parse_announcement(content, title=title, fund_code='019442', share_class='C')
        self.assertEqual(res_c.direct_daily_limit, 100)
        self.assertEqual(res_c.direct_limit_status, '限100元/日')
        self.assertEqual(res_c.agency_daily_limit, 5)
        self.assertEqual(res_c.agency_limit_status, '限5元/日')
        self.assertEqual(res_c.quota_sharing, 'INDEPENDENT')

    def test_dacheng_dual_quota(self):
        """测试大成基金双轨公告：代销100元，直销1000元"""
        title = "大成标普500等权重指数证券投资基金调整大额申购限额的公告"
        content = (
            "大成基金管理有限公司决定自2026年3月18日起调整本基金的大额申购限额。"
            "在代销机构渠道，单日申购本基金A类及C类份额上限为100元；"
            "在本公司直销电子交易平台，单日申购上限为1000元人民币。"
        )
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='096001', share_class='A')
        self.assertEqual(res.direct_daily_limit, 1000)
        self.assertEqual(res.direct_limit_status, '限1000元/日')
        self.assertEqual(res.agency_daily_limit, 100)
        self.assertEqual(res.agency_limit_status, '限100元/日')

    def test_adjust_target_extraction(self):
        """测试由 X 调整为 Y 模式：必须准确提取调整后的目标 Y，不能被原限额 X 污染"""
        title = "招商基金关于调整大额申购限额的公告"
        content = (
            "自2026年8月1日起，招商纳斯达克100ETF联接基金直销电子交易平台的单日申购限额"
            "由100元下调至10元人民币。投资者应合理安排资金。"
        )
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='019548', share_class='C')
        self.assertEqual(res.direct_daily_limit, 10)
        self.assertEqual(res.direct_limit_status, '限10元/日')
        self.assertEqual(res.event_type, 'ADJUST')

    def test_code_table_exact_matching(self):
        """测试南方基金表格行精准匹配（如 021000）"""
        title = "南方标普500ETF联接基金相关业务公告"
        content = (
            "南方基金管理股份有限公司决定调整部分基金申购业务限制金额如下："
            "南方标普500联接A（004342）限制金额为10000元；"
            "南方标普500联接I（021000）在直销柜台限制金额200元；"
            "南方标普500联接C（004343）限制金额为5000元。"
        )
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='021000', share_class='I')
        self.assertEqual(res.direct_daily_limit, 200)
        self.assertEqual(res.direct_limit_status, '限200元/日')

    def test_direct_suspension_detection(self):
        """测试直销渠道暂停申购检测（带平台修饰符）"""
        title = "华夏基金关于暂停部分业务的公告"
        content = (
            "为保证基金平稳运作，华夏基金管理有限公司决定自2026年6月1日起，"
            "暂停在华夏直销电子交易平台的申购业务。代销渠道业务保持不变。"
        )
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='018064', share_class='A')
        self.assertEqual(res.direct_daily_limit, 0)
        self.assertEqual(res.direct_limit_status, '暂停申购')
        self.assertEqual(res.event_type, 'SUSPEND')

    def test_resumption_announcement(self):
        """测试恢复申购公告"""
        title = "博时基金关于恢复大额申购业务的公告"
        content = "博时标普500ETF联接基金自2026年5月10日起取消大额申购限制，恢复正常申购业务。"
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='006075', share_class='A')
        self.assertIsNone(res.direct_daily_limit)
        self.assertEqual(res.direct_limit_status, '开放申购')
        self.assertEqual(res.event_type, 'RESUME')

    def test_tianhong_d_class_not_offered_direct(self):
        """测试天弘D类基金直销渠道未上线/未开通判定"""
        title = "天弘纳斯达克100指数型发起式证券投资基金(QDII)之D类基金份额开放日常申购、赎回及定期定额投资业务公告"
        content = (
            "6. 本基金 D 类基金份额的销售机构。"
            "6.1 直销机构：本基金 D 类基金份额暂不上线直销机构。"
            "6.2 其他销售机构：详见基金管理人网站公示。"
        )
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='022525', share_class='D')
        self.assertEqual(res.direct_daily_limit, 0)
        self.assertEqual(res.direct_limit_status, '未开通直销')
        self.assertEqual(res.event_type, 'NOT_OFFERED')

    def test_quota_sharing_combined(self):
        """测试多份额合并共享额度判定"""
        content = "本基金 A 类、C 类基金份额合并计算，单日每个基金账户累计申购金额合计不得超过 10 元人民币。"
        res = FinancialEventFSM.parse_announcement(content, title="", fund_code='019441', share_class='A')
        self.assertEqual(res.quota_sharing, 'SHARED')
        self.assertIn('合并计算', res.quota_shared_desc)

    def test_quota_sharing_separate(self):
        """测试多份额独立分别计算额度判定"""
        content = "对建信纳斯达克 100 指数型证券投资基金（QDII）人民币份额（代码：539001、012752、023422）单日累计高于 10 元的业务进行限制（不同份额分别计算）。"
        res = FinancialEventFSM.parse_announcement(content, title="", fund_code='023422', share_class='D')
        self.assertEqual(res.quota_sharing, 'INDEPENDENT')
        self.assertIn('独立计算', res.quota_shared_desc)

    def test_empty_content_safety(self):
        """测试空文本输入安全性"""
        res = FinancialEventFSM.parse_announcement("", title="", fund_code='000000')
        self.assertIsNone(res.direct_daily_limit)
        self.assertIsNone(res.direct_limit_status)
        self.assertEqual(len(res.clauses), 0)

    def test_t_class_share_isolation(self):
        """测试 T 类等任意字母份额专属公告严格隔离，绝不污染 A/C/I 类份额"""
        title = "华泰柏瑞纳斯达克100ETF发起式联接基金(QDII)T类份额开放日常申购及限制大额申购业务公告"
        content = (
            "本基金T类基金份额（代码：032048）自2026年12月7日起开放日常申购，"
            "T类份额暂不开通本公司直销渠道，代销机构单日累计申购上限为5元。"
        )
        for sc, code in [('A', '019524'), ('C', '019525'), ('I', '022664')]:
            res = FinancialEventFSM.parse_announcement(content, title=title, fund_code=code, share_class=sc)
            self.assertNotEqual(res.direct_limit_status, '未开通直销')
        res_t = FinancialEventFSM.parse_announcement(content, title=title, fund_code='032048', share_class='T')
        self.assertEqual(res_t.direct_limit_status, '未开通直销')
        self.assertEqual(res_t.direct_daily_limit, 0)

    def test_composite_resume_and_restrict_100(self):
        """测试复合公告（恢复申购 + 限制大额100元），如天弘标普500/纳指100 D类，不得误判为无限额开放"""
        title = "天弘基金管理有限公司关于天弘标普500发起式证券投资基金(QDII-FOF)恢复申购、定期定额投资业务及限制大额申购、定期定额投资业务的公告"
        content = """
        天弘基金管理有限公司关于天弘标普 500 发起式证券投资基金（QDII-FOF）恢复申购、定期定额投资业务及限制大额申购、定期定额投资业务的公告
        下属分级基金的交易代码 007721 007722 022523
        该分级基金是否恢复申购（定期定额投资）业务 是 是 是
        （1）本公司决定自 2026 年 9 月 2 日起恢复办理本基金的申购（含定期定额投资）业务并于同日起限制大额申购（含定期定额投资）业务，
        即暂停本基金单个基金份额单笔金额 100 元以上（不含 100 元）的申购业务申请，且单个基金账户单日累计申购单个基金份额的金额不得超过 100 元。
        本基金恢复办理大额申购（含定期定额投资）业务的具体时间，本公司将另行公告。
        """
        res = FinancialEventFSM.parse_announcement(
            content, title=title, fund_code='022523', share_class='D', ann_id='AN202609011828844257'
        )
        self.assertEqual(res.direct_limit_status, '限100元/日')
        self.assertEqual(res.direct_daily_limit, 100)
        self.assertEqual(res.agency_limit_status, '限100元/日')
        self.assertEqual(res.agency_daily_limit, 100)

    def test_grouped_share_class_clause_extracts_all_classes(self):
        """组合份额写法（如 A、C类 / A/C类）必须同时识别前置与后置份额，不漏检 A 类"""
        content = "自2026年12月4日起，本基金A、C类基金份额单日单个基金账户累计申购金额不得超过10元。"
        res_a = FinancialEventFSM.parse_announcement(content, fund_code='000001', share_class='A')
        res_c = FinancialEventFSM.parse_announcement(content, fund_code='000002', share_class='C')
        res_t = FinancialEventFSM.parse_announcement(content, fund_code='000003', share_class='T')
        self.assertEqual(res_a.agency_daily_limit, 10)
        self.assertEqual(res_c.agency_daily_limit, 10)
        self.assertIsNone(res_t.agency_daily_limit)

    def test_gf_nasdaq_resume_title_with_per_class_numeric_caps(self):
        """测试广发纳指100真实公告 AN202612041832362004：标题仅写恢复申购（无大额字样）、表格是否恢复申购=是，
        但正文第2条按份额分别规定 A/C 类限额 5.00 元、F 类限额 200.00 元，不得误判为无限额开放或跨份额污染"""
        title = "关于广发纳斯达克100交易型开放式指数证券投资基金联接基金(QDII)A类、C类及F类人民币份额恢复申购(含转换转入、定期定额和不定额投资)业务的公告"
        content = """
        广发基金管理有限公司
        关于广发纳斯达克 100 交易型开放式指数证券投资基金联接基金（QDII）A 类、
        C 类及 F 类人民币份额恢复申购（含转换转入、定期定额和不定额投资）业务的公告
        下属分级基金的交易代码 270042 006479 021778 030959 000055 006480
        该分级基金是否恢复申购（转换转入、定期定额和不定额投资） 是 是 是 - - -
        2.其他需要提示的事项
        为满足投资者的投资需求，广发基金管理有限公司（以下简称“本公司”）
        决定自 2026 年 12 月4 日起恢复广发纳斯达克 100 交易型开放式指数证券投资基
        金联接基金（QDII）（以下简称“本基金”）A 类、C 类及 F 类人民币份额的申购（含转换转入、定期定额和不定额投资）业务，并调整投资者单日单个基金账户申购（含定期定额和不定额投资）及转换转入本基金该类基金份额的业务限额，具体措施如下：

        本基金 A 类人民币份额、C 类人民币份额调整投资者单日单个基金账户申购
        （含定期定额和不定额投资）及转换转入本基金该类份额的业务限额为 5.00 元。

        本基金 F 类人民币份额调整投资者单日单个基金账户申购（含定期定额和不
        定额投资）及转换转入本基金该类份额的业务限额为 200.00 元，申请确认规则同上。

        不同份额的申请将单独计算限额，并按上述规则进行确认。
        """
        res_a = FinancialEventFSM.parse_announcement(
            content, title=title, fund_code='270042', share_class='A', ann_id='AN202612041832362004'
        )
        self.assertEqual(res_a.direct_daily_limit, 5)
        self.assertEqual(res_a.direct_limit_status, '限5元/日')
        self.assertEqual(res_a.agency_daily_limit, 5)
        self.assertEqual(res_a.agency_limit_status, '限5元/日')
        self.assertEqual(res_a.quota_sharing, 'INDEPENDENT')

        res_c = FinancialEventFSM.parse_announcement(
            content, title=title, fund_code='006479', share_class='C', ann_id='AN202612041832362004'
        )
        self.assertEqual(res_c.direct_daily_limit, 5)
        self.assertEqual(res_c.direct_limit_status, '限5元/日')
        self.assertEqual(res_c.agency_daily_limit, 5)
        self.assertEqual(res_c.agency_limit_status, '限5元/日')

        res_f = FinancialEventFSM.parse_announcement(
            content, title=title, fund_code='021778', share_class='F', ann_id='AN202612041832362004'
        )
        self.assertEqual(res_f.direct_daily_limit, 200)
        self.assertEqual(res_f.direct_limit_status, '限200元/日')
        self.assertFalse(res_f.is_agency_explicit)
        self.assertFalse(res_f.is_direct_explicit)

    def test_hybrid_cancel_and_restrict_with_historical_cap(self):
        """混合公告：A/C 类显式取消大额申购限制，F 类限额 200 元，且正文提及历史限额 100 元时，A/C 不得被历史/全局限额覆盖"""
        title = "关于某纳斯达克100联接基金恢复申购及调整大额申购限额的公告"
        content = """
        下属分级基金的交易代码 270042 006479 021778
        该分级基金是否恢复申购 是 是 是
        本基金A类（270042）、C类（006479）人民币份额自2026年12月4日起取消大额申购限制，恢复正常申购业务。
        本基金F类（021778）人民币份额单日单个基金账户累计申购金额不得超过200.00元。
        此前本基金单日单个基金账户累计申购金额限额为100.00元。
        """
        res_a = FinancialEventFSM.parse_announcement(content, title=title, fund_code='270042', share_class='A')
        self.assertEqual(res_a.direct_limit_status, '开放申购')
        self.assertIsNone(res_a.direct_daily_limit)
        self.assertEqual(res_a.agency_limit_status, '开放申购')
        self.assertIsNone(res_a.agency_daily_limit)

        res_f = FinancialEventFSM.parse_announcement(content, title=title, fund_code='021778', share_class='F')
        self.assertEqual(res_f.direct_limit_status, '限200元/日')
        self.assertEqual(res_f.direct_daily_limit, 200)

    def test_cancel_limit_with_intervening_share_class_and_historical_cap(self):
        """正文先提历史限额、后以“取消本基金A类份额（270042）大额申购限制，恢复正常申购业务”解除限额时，应判定为开放申购"""
        title = "关于某基金恢复大额申购业务的公告"
        content = """
        此前本基金A类份额（270042）单日单个基金账户累计申购金额不得超过100元。
        现本公司决定自2026年12月4日起取消本基金A类份额（270042）大额申购限制，恢复正常申购业务。
        """
        res = FinancialEventFSM.parse_announcement(content, title=title, fund_code='270042', share_class='A')
        self.assertEqual(res.direct_limit_status, '开放申购')
        self.assertIsNone(res.direct_daily_limit)
        self.assertEqual(res.agency_limit_status, '开放申购')
        self.assertIsNone(res.agency_daily_limit)

    def test_jpmorgan_multirow_split_channel_table_dec18(self):
        """测试摩根2026-12-18多基金纵向规则表真实公告 AN202612171832825313：
        A类(017641/019172)渠道规则垂直拆行（上行代销限额1元、下行直销暂停申购），
        C类(019305/019173)单行全渠道暂停申购且行首带序号（1 019305 / 2 019173），不得串行或拼接序号。"""
        title = "摩根基金管理(中国)有限公司关于旗下部分基金调整申购、定期定额投资及转换转入业务限制规则的公告"
        content = """
 摩根基金管理（中国）有限公司关于旗下部分基金调整申购、定期定额投资及
                    转换转入业务限制规则的公告

    为保护基金份额持有人利益，保障基金平稳运作，摩根基金管理（中国）有
限公司自 2026 年 12 月 18 日起，调整旗下部分基金申购（含定期定额投资及转
换转入，下同）业务规则。具体情况如下：

  一、适用基金及限制规则

序号  份额代码                份额简称                        限制规则

                                                          代销机构：限额 1 元
      017641      摩根标普 500 指数(QDII)人民币 A

                                                          直销机构：暂停申购

 1    019305      摩根标普 500 指数(QDII)人民币 C            暂停申购

      017642        摩根标普 500 指数(QDII)美钞              暂停申购

      017643        摩根标普 500 指数(QDII)美汇              暂停申购

                                                          代销机构：限额 1 元
      019172    摩根纳斯达克 100 指数(QDII) 人民币 A

                                                          直销机构：暂停申购

 2    019173    摩根纳斯达克 100 指数(QDII)人民币 C          暂停申购

 3    007280          摩根日本精选股票(QDII)A                限额 1 元

    二、特别提示

    2、对于限制申购（含定期定额投资及转换转入）金额的基金，单个基金账户单个份额类别的单日申购（含定期定额投资及转换转入）金额累计不得超过限额。
        """
        for code in ('017641', '019172'):
            res_a = FinancialEventFSM.parse_announcement(
                content, title=title, fund_code=code, share_class='A', ann_id='AN202612171832825313'
            )
            self.assertEqual(res_a.agency_daily_limit, 1, f"{code} agency should be 1")
            self.assertEqual(res_a.agency_limit_status, '限1元/日', f"{code} agency status")
            self.assertTrue(res_a.is_agency_explicit)
            self.assertEqual(res_a.direct_daily_limit, 0, f"{code} direct should be 0")
            self.assertEqual(res_a.direct_limit_status, '暂停申购', f"{code} direct status")
            self.assertTrue(res_a.is_direct_explicit)
            self.assertEqual(res_a.quota_sharing, 'INDEPENDENT')

        for code in ('019305', '019173'):
            res_c = FinancialEventFSM.parse_announcement(
                content, title=title, fund_code=code, share_class='C', ann_id='AN202612171832825313'
            )
            self.assertEqual(res_c.agency_daily_limit, 0, f"{code} agency should be 0")
            self.assertEqual(res_c.agency_limit_status, '暂停申购', f"{code} agency status")
            self.assertEqual(res_c.direct_daily_limit, 0, f"{code} direct should be 0")
            self.assertEqual(res_c.direct_limit_status, '暂停申购', f"{code} direct status")
            self.assertEqual(res_c.quota_sharing, 'INDEPENDENT')

    def test_nanfang_horizontal_amount_table_and_comma_split_dec31(self):
        """测试南方纳斯达克100 2026-12-30公告 AN202612301833378582：
        横向限制金额表（016452/016453/032025 限2元、021000 限40元）与逗号分隔的多份额句式必须精确绑定各自限额。"""
        title = "关于调整南方纳斯达克100指数发起式证券投资基金(QDII)申购、定投及转换转入业务金额限制的公告"
        content = """
        下属基金份额的代码                016452          016453          032025          021000
        该基金份额的限制金额              2 元              2 元              2 元              40 元
        2 其他需要提示的事项
        （1）本公司自 2026 年 12 月 31 日起将调整本基金下属各类基金份额的大额申购、定投和转换转入金额限制，调整后本基金 A 类、C 类、T 类基金份额限额 2 元，I 类基金份额限额 40 元，各类基金份额的申请金额每类单独计算。
        """
        for code, sc, exp_amt in [('016452', 'A', 2), ('016453', 'C', 2), ('021000', 'I', 40)]:
            res = FinancialEventFSM.parse_announcement(
                content, title=title, fund_code=code, share_class=sc, ann_id='AN202612301833378582'
            )
            self.assertEqual(res.agency_daily_limit, exp_amt, f"{code} agency limit mismatch")
            self.assertEqual(res.agency_limit_status, f'限{exp_amt}元/日')
            self.assertEqual(res.direct_daily_limit, exp_amt, f"{code} direct limit mismatch")
            self.assertEqual(res.direct_limit_status, f'限{exp_amt}元/日')
            self.assertEqual(res.quota_sharing, 'INDEPENDENT')


if __name__ == '__main__':
    unittest.main()
