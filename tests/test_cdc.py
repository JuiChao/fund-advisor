#!/usr/bin/env python3
"""
CDC 增量变更流与并发抓取单元测试
"""
import unittest
import sys
import os
from unittest.mock import patch, MagicMock

sys.path.append(os.path.join(os.path.dirname(__file__), '..', 'scraper'))
from scrape import (
    detect_cdc_affected_funds,
    scrape_single_fund_record,
    load_cached_funds,
    FUND_LIST
)


class TestCDCIncremental(unittest.TestCase):
    def setUp(self):
        self.universe_codes = ['019441', '096001', '000834', '018064']
        self.fallback_data = {
            '019441': {'name': '万家纳斯达克100指数发起(QDII)A', 'index_type': '纳斯达克100'},
            '096001': {'name': '大成标普500等权指数(QDII)A类', 'index_type': '标普500'},
            '000834': {'name': '大成纳斯达克100ETF联接(QDII)A', 'index_type': '纳斯达克100'},
            '018064': {'name': '华夏标普500ETF发起式联接(QDII)A', 'index_type': '标普500'},
        }

    def test_detect_affected_funds_by_fundcode(self):
        feed_items = [
            {
                'FUNDCODE': '019441',
                'TITLE': '关于万家纳斯达克100指数发起(QDII)A调整大额申购业务限额的公告',
                'PUBLISHDATEDesc': '2026-10-03',
                'ID': 'AN202610030001'
            },
            {
                'FUNDCODE': '999999',  # 非宇宙标的
                'TITLE': '关于某某股票型基金暂停大额申购的公告',
                'PUBLISHDATEDesc': '2026-10-03',
                'ID': 'AN202610030002'
            }
        ]
        affected = detect_cdc_affected_funds(feed_items, self.universe_codes, self.fallback_data)
        self.assertIn('019441', affected)
        self.assertNotIn('999999', affected)

    def test_detect_affected_funds_by_title_mention(self):
        feed_items = [
            {
                'FUNDCODE': None,  # FUNDCODE 为空但标题提及代码
                'TITLE': '关于大成标普500(096001)恢复大额申购业务的公告',
                'PUBLISHDATEDesc': '2026-10-03',
                'ID': 'AN202610030003'
            }
        ]
        affected = detect_cdc_affected_funds(feed_items, self.universe_codes, self.fallback_data)
        self.assertIn('096001', affected)

    def test_ignore_holiday_announcements(self):
        feed_items = [
            {
                'FUNDCODE': '018064',
                'TITLE': '关于主要投资市场节假日暂停申购、赎回等业务的公告',
                'PUBLISHDATEDesc': '2026-10-03',
                'ID': 'AN202610030004'
            },
            {
                'FUNDCODE': '000834',
                'TITLE': '关于境外非交易日暂停申购的公告',
                'PUBLISHDATEDesc': '2026-10-03',
                'ID': 'AN202610030005'
            }
        ]
        affected = detect_cdc_affected_funds(feed_items, self.universe_codes, self.fallback_data)
        self.assertEqual(len(affected), 0)

    def test_ignore_unrelated_announcements(self):
        feed_items = [
            {
                'FUNDCODE': '019441',
                'TITLE': '2026年第2季度报告',  # 非限额/申购类公告
                'PUBLISHDATEDesc': '2026-10-03',
                'ID': 'AN202610030006'
            }
        ]
        affected = detect_cdc_affected_funds(feed_items, self.universe_codes, self.fallback_data)
        self.assertEqual(len(affected), 0)

    @patch('scrape.scrape_fund_page')
    def test_scrape_single_fund_record_incremental_reuses_cache(self, mock_fund_page):
        mock_fund_page.return_value = {
            'return_1yr': 0.185,
            'volatility': 0.22,
            'tracking_error': 0.005,
            'scale': 25.5
        }
        fallback_item = {
            'code': '019441',
            'name': '万家纳斯达克100指数发起(QDII)A',
            'full_name': '万家纳斯达克100指数证券投资基金',
            'mgmt_fee': 0.005,
            'custody_fee': 0.0015,
            'sales_fee': 0.0,
            'purchase_fee': 0.0012,
            'daily_limit': 10,
            'limit_status': '限10元/日',
            'direct_daily_limit': 100,
            'direct_limit_status': '限100元/日',
        }
        cached_item = dict(fallback_item)

        merged, total_fields = scrape_single_fund_record(
            code='019441',
            index_type='纳斯达克100',
            fallback_item=fallback_item,
            cached_item=cached_item,
            full_refresh=False
        )

        # 验证行情指标已更新
        self.assertEqual(merged['return_1yr'], 0.185)
        self.assertEqual(merged['volatility'], 0.22)
        # 验证静态档案与直销限额从缓存精准复用
        self.assertEqual(merged['mgmt_fee'], 0.005)
        self.assertEqual(merged['custody_fee'], 0.0015)
        self.assertEqual(merged['daily_limit'], 10)
        self.assertEqual(merged['limit_status'], '限10元/日')
        self.assertEqual(merged['direct_daily_limit'], 100)
        self.assertEqual(merged['direct_limit_status'], '限100元/日')

    def test_cdc_isolates_t_class_announcement(self):
        """CDC 公告流中 T 类份额专属公告不得触发同家族 A/C/I 类重抓"""
        universe = ['019524', '019525', '022664']
        fb = {
            '019524': {'name': '华泰柏瑞纳斯达克100ETF发起式联接(QDII)A', 'index_type': '纳斯达克100', 'share_class': 'A', 'manager_company': '华泰柏瑞基金'},
            '019525': {'name': '华泰柏瑞纳斯达克100ETF发起式联接(QDII)C', 'index_type': '纳斯达克100', 'share_class': 'C', 'manager_company': '华泰柏瑞基金'},
            '022664': {'name': '华泰柏瑞纳斯达克100ETF发起式联接(QDII)I', 'index_type': '纳斯达克100', 'share_class': 'I', 'manager_company': '华泰柏瑞基金'},
        }
        feed_items = [
            {
                'FUNDCODE': '019524',
                'TITLE': '华泰柏瑞纳斯达克100交易型开放式指数证券投资基金发起式联接基金(QDII)T类份额开放日常申购及限制大额申购业务公告',
                'PUBLISHDATEDesc': '2026-12-04',
                'ID': 'AN202612041832352834'
            }
        ]
        affected = detect_cdc_affected_funds(feed_items, universe, fb)
        self.assertEqual(len(affected), 0)

    @patch('scrape.scrape_limit_announcement')
    @patch('scrape.scrape_fund_page')
    def test_live_positive_quota_overrides_stale_suspension(self, mock_fund_page, mock_ann):
        """实盘页面已明确开放正向限额(如限5元/日)而 F10 停购公告已陈旧(>1天)时，应采信实盘正向限额"""
        mock_fund_page.return_value = {
            'limit_status': '限5元/日',
            'daily_limit': 5,
            'return_1yr': 0.25,
        }
        mock_ann.return_value = {
            'limit_announcement_id': 'AN202001010000000001',
            'announcement_pub_date': '2020-01-01',
            'direct_limit_status': '暂停申购',
            'direct_daily_limit': 0,
            'agency_limit_status': '暂停申购',
            'agency_daily_limit': 0,
        }
        fallback_item = {
            'code': '270042',
            'name': '广发纳斯达克100ETF联接人民币(QDII)A',
            'share_class': 'A',
            'daily_limit': 0,
            'limit_status': '暂停申购',
            'direct_daily_limit': 0,
            'direct_limit_status': '暂停申购',
            'limit_announcement_id': 'AN202001010000000001',
            'announcement_pub_date': '2020-01-01',
        }
        merged, _ = scrape_single_fund_record(
            code='270042',
            index_type='纳斯达克100',
            fallback_item=fallback_item,
            cached_item=dict(fallback_item),
            full_refresh=False
        )
        self.assertEqual(merged['limit_status'], '限5元/日')
        self.assertEqual(merged['daily_limit'], 5)
        self.assertEqual(merged['direct_limit_status'], '限5元/日')
        self.assertEqual(merged['direct_daily_limit'], 5)

    def test_extract_title_share_classes_grouped_and_abbreviations(self):
        """extract_title_share_classes 支持 A、C类 / A/C类 / A、C、I类，同时排除 ETF/QDII/LOF 缩写"""
        from scrape import extract_title_share_classes
        self.assertEqual(
            extract_title_share_classes('关于某基金A、C类基金份额暂停大额申购的公告'),
            {'A', 'C'}
        )
        self.assertEqual(
            extract_title_share_classes('关于某基金A/C类份额限制大额申购的公告'),
            {'A', 'C'}
        )
        self.assertEqual(
            extract_title_share_classes('关于某基金ETF份额及联接基金A、C、I类份额的公告'),
            {'A', 'C', 'I'}
        )
        self.assertEqual(
            extract_title_share_classes('华泰柏瑞纳斯达克100ETF联接(QDII)T类份额开放申购公告'),
            {'T'}
        )

    @patch('scrape.scrape_limit_announcement')
    @patch('scrape.scrape_fund_page')
    def test_cached_agency_limit_fallback_does_not_override_direct_suspension(self, mock_fund_page, mock_ann):
        """实盘页面临时显示暂停申购而无新公告时，增量回填缓存的代销限额不得误触发“实盘正向恢复”覆盖直销停购"""
        mock_fund_page.return_value = {
            'limit_status': '暂停申购',
            'daily_limit': 0,
            'return_1yr': -0.02,
        }
        mock_ann.return_value = {
            'limit_announcement_id': 'AN202612171832825313',
            'announcement_pub_date': '2026-12-18',
            'direct_limit_status': '暂停申购',
            'direct_daily_limit': 0,
            'agency_limit_status': '限1元/日',
            'agency_daily_limit': 1,
            'is_direct_explicit': True,
            'is_agency_explicit': True,
        }
        cached_item = {
            'code': '019172',
            'name': '摩根纳斯达克100指数(QDII)人民币A',
            'share_class': 'A',
            'daily_limit': 1,
            'limit_status': '限1元/日',
            'direct_daily_limit': 0,
            'direct_limit_status': '暂停申购',
            'limit_announcement_id': 'AN202612171832825313',
            'announcement_pub_date': '2026-12-18',
        }
        merged, _ = scrape_single_fund_record(
            code='019172',
            index_type='纳斯达克100',
            fallback_item=dict(cached_item),
            cached_item=dict(cached_item),
            full_refresh=False
        )
        self.assertEqual(merged['limit_status'], '限1元/日')
        self.assertEqual(merged['daily_limit'], 1)
        self.assertEqual(merged['direct_limit_status'], '暂停申购')
        self.assertEqual(merged['direct_daily_limit'], 0)

    @patch('scrape.scrape_limit_announcement')
    @patch('scrape.scrape_fund_page')
    def test_future_effective_suspension_not_overridden_by_live_quota(self, mock_fund_page, mock_ann):
        """未来生效的停购公告（如发布于2天前、生效日为未来）绝不得被判定为陈旧停购而被当前实盘限额覆盖"""
        mock_fund_page.return_value = {
            'limit_status': '限5元/日',
            'daily_limit': 5,
            'return_1yr': 0.15,
        }
        mock_ann.return_value = {
            'limit_announcement_id': 'AN202001010000000001',
            'announcement_pub_date': '2020-01-01',
            'effective_date': '2099-01-04',
            'direct_limit_status': '暂停申购',
            'direct_daily_limit': 0,
            'agency_limit_status': '暂停申购',
            'agency_daily_limit': 0,
        }
        cached_item = {
            'code': '022664',
            'name': '华泰柏瑞纳斯达克100ETF发起式联接(QDII)I',
            'share_class': 'I',
            'daily_limit': 5,
            'limit_status': '限5元/日',
            'direct_daily_limit': 5,
            'direct_limit_status': '限5元/日',
            'limit_announcement_id': 'AN202609221829732369',
        }
        merged, _ = scrape_single_fund_record(
            code='022664',
            index_type='纳斯达克100',
            fallback_item=dict(cached_item),
            cached_item=dict(cached_item),
            full_refresh=True
        )
        self.assertEqual(merged['limit_status'], '暂停申购')
        self.assertEqual(merged['daily_limit'], 0)
        self.assertEqual(merged['direct_limit_status'], '暂停申购')
        self.assertEqual(merged['direct_daily_limit'], 0)


if __name__ == '__main__':
    unittest.main()
