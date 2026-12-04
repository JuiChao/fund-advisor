#!/usr/bin/env python3
"""
QDII 限购变更追踪器单元测试
"""
import unittest
import os
import sys
import tempfile
import json

sys.path.append(os.path.join(os.path.dirname(__file__), '..', 'scraper'))
from limit_tracker import (
    parse_limit_val,
    classify_channel_direction,
    diff_fund_limits,
    find_substitutes,
    update_limit_changes_file
)


class TestLimitTracker(unittest.TestCase):
    def setUp(self):
        self.mock_funds = [
            {
                'code': '019441',
                'name': '万家纳斯达克100指数发起式(QDII)A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限10元/日',
                'daily_limit': 10,
                'direct_limit_status': '限100元/日',
                'direct_daily_limit': 100,
                'mgmt_fee': 0.005,
                'custody_fee': 0.0015,
                'sales_fee': 0.0,
                'score': 85.0
            },
            {
                'code': '000834',
                'name': '大成纳斯达克100ETF联接(QDII)A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限100元/日',
                'daily_limit': 100,
                'direct_limit_status': '限1000元/日',
                'direct_daily_limit': 1000,
                'mgmt_fee': 0.005,
                'custody_fee': 0.0015,
                'sales_fee': 0.0,
                'score': 90.0
            },
            {
                'code': '096001',
                'name': '大成标普500等权指数(QDII)A类',
                'index_type': '标普500',
                'share_class': 'A',
                'limit_status': '限1000元/日',
                'daily_limit': 1000,
                'direct_limit_status': '限1000元/日',
                'direct_daily_limit': 1000,
                'mgmt_fee': 0.008,
                'custody_fee': 0.002,
                'sales_fee': 0.0,
                'score': 88.0
            }
        ]

    def test_parse_limit_val(self):
        self.assertEqual(parse_limit_val(100, '限100元/日'), 100.0)
        self.assertEqual(parse_limit_val(None, '暂停申购'), 0.0)
        self.assertEqual(parse_limit_val(None, '限500元/日'), 500.0)
        self.assertEqual(parse_limit_val(None, '开放申购'), 999999999.0)

    def test_classify_direction_relaxed(self):
        # 暂停 -> 恢复限额
        d = classify_channel_direction('暂停申购', None, '限100元/日', 100)
        self.assertEqual(d, 'RELAXED')

        # 额度上调 10 -> 100
        d = classify_channel_direction('限10元/日', 10, '限100元/日', 100)
        self.assertEqual(d, 'RELAXED')

    def test_classify_direction_tightened(self):
        # 额度下调 100 -> 10
        d = classify_channel_direction('限100元/日', 100, '限10元/日', 10)
        self.assertEqual(d, 'TIGHTENED')

        # 开放 -> 暂停
        d = classify_channel_direction('开放申购', None, '暂停申购', None)
        self.assertEqual(d, 'TIGHTENED')

    def test_diff_fund_limits_detects_changes(self):
        old_map = {
            '019441': {
                'code': '019441',
                'name': '万家纳斯达克100指数发起式(QDII)A',
                'index_type': '纳斯达克100',
                'limit_status': '限100元/日',
                'daily_limit': 100,
                'direct_limit_status': '限1000元/日',
                'direct_daily_limit': 1000
            }
        }
        # 新数据中 019441 额度下调为 10 和 100
        new_list = [self.mock_funds[0], self.mock_funds[1]]
        changes = diff_fund_limits(old_map, new_list, today_str='2026-10-07')

        self.assertEqual(len(changes), 1)
        ch = changes[0]
        self.assertEqual(ch['code'], '019441')
        self.assertEqual(ch['change_type'], 'TIGHTENED')
        self.assertEqual(ch['agency']['before_limit'], 100)
        self.assertEqual(ch['agency']['after_limit'], 10)
        self.assertIn('000834', [s['code'] for s in ch['substitutes']])

    def test_find_substitutes_filters_same_index(self):
        subs = find_substitutes(self.mock_funds[0], self.mock_funds)
        self.assertTrue(len(subs) >= 1)
        # 应该推荐 000834，而不是标普500的 096001
        self.assertEqual(subs[0]['code'], '000834')
        self.assertEqual(subs[0]['index_type'], '纳斯达克100')

    def test_update_limit_changes_file_persistence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            old_f_path = os.path.join(tmpdir, 'funds_old.json')
            ch_f_path = os.path.join(tmpdir, 'limit_changes.json')

            old_data = [
                {
                    'code': '019441',
                    'limit_status': '限100元/日',
                    'daily_limit': 100,
                    'direct_limit_status': '限1000元/日',
                    'direct_daily_limit': 1000
                }
            ]
            with open(old_f_path, 'w', encoding='utf-8') as f:
                json.dump(old_data, f)

            result, changes = update_limit_changes_file(
                self.mock_funds,
                old_funds_path=old_f_path,
                changes_path=ch_f_path
            )

            self.assertEqual(result['today_count'], 1)
            self.assertEqual(len(changes), 1)
            self.assertTrue(os.path.exists(ch_f_path))

            # 二次运行去重测试
            result2, changes2 = update_limit_changes_file(
                self.mock_funds,
                old_funds_path=old_f_path,
                changes_path=ch_f_path
            )
            # 今天仍是1条，不重复叠加
            self.assertEqual(result2['today_count'], 1)

    def test_deduplicate_multiple_changes_same_fund_within_week(self):
        """同一基金一周内发生多次变动时，只保留最新的一笔记录"""
        with tempfile.TemporaryDirectory() as tmpdir:
            ch_f_path = os.path.join(tmpdir, 'limit_changes.json')
            old_f_path = os.path.join(tmpdir, 'funds_old.json')

            # 初始历史数据：广发纳指 10-13 变动
            initial_history = {
                'last_updated': '2026-10-13T18:00:00',
                'today_date': '2026-10-13',
                'today_count': 1,
                'recent_7d_count': 1,
                'total_monitored': 60,
                'history': [
                    {
                        'code': '006479',
                        'name': '广发纳指100ETF联接(QDII)人民币A',
                        'date': '2026-10-13',
                        'timestamp': '2026-10-13T09:00:00',
                        'change_type': 'RELAXED',
                        'summary': '代销额度放宽至100元'
                    }
                ]
            }
            with open(ch_f_path, 'w', encoding='utf-8') as f:
                json.dump(initial_history, f)

            # 旧基金状态（代销100元）
            old_data = [
                {
                    'code': '006479',
                    'name': '广发纳指100ETF联接(QDII)人民币A',
                    'index_type': '纳斯达克100',
                    'share_class': 'A',
                    'limit_status': '限100元/日',
                    'daily_limit': 100,
                    'direct_limit_status': '限1000元/日',
                    'direct_daily_limit': 1000
                }
            ]
            with open(old_f_path, 'w', encoding='utf-8') as f:
                json.dump(old_data, f)

            # 新基金状态（10-14 暂停申购）
            new_funds = [
                {
                    'code': '006479',
                    'name': '广发纳指100ETF联接(QDII)人民币A',
                    'index_type': '纳斯达克100',
                    'share_class': 'A',
                    'limit_status': '暂停申购',
                    'daily_limit': None,
                    'direct_limit_status': '限1000元/日',
                    'direct_daily_limit': 1000,
                    'mgmt_fee': 0.005,
                    'custody_fee': 0.0015,
                    'sales_fee': 0.0,
                    'score': 85.0
                }
            ]

            result, changes = update_limit_changes_file(
                new_funds,
                old_funds_path=old_f_path,
                changes_path=ch_f_path
            )

            # 验证只保留了 1 条记录，且为最新 10-14 的变动，旧的 10-13 变动被剔除
            codes = [h['code'] for h in result['history']]
            self.assertEqual(codes, ['006479'])
            self.assertEqual(len(result['history']), 1)
            self.assertEqual(result['history'][0]['change_type'], 'TIGHTENED')
            self.assertIn('暂停申购', result['history'][0]['summary'])


    def test_single_channel_tightened_with_unchanged(self):
        """测试单渠道额度下调，另一渠道维持不变（如万家纳指100：代销10->5，直销维持100）"""
        old_map = {
            '019441': {
                'code': '019441',
                'name': '万家纳斯达克100指数发起式(QDII)A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限10元/日',
                'daily_limit': 10,
                'direct_limit_status': '限100元/日',
                'direct_daily_limit': 100
            }
        }
        new_list = [
            {
                'code': '019441',
                'name': '万家纳斯达克100指数发起式(QDII)A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限5元/日',
                'daily_limit': 5,
                'direct_limit_status': '限100元/日',
                'direct_daily_limit': 100
            }
        ]
        changes = diff_fund_limits(old_map, new_list, today_str='2026-10-21')
        self.assertEqual(len(changes), 1)
        ch = changes[0]
        self.assertEqual(ch['change_type'], 'TIGHTENED')
        self.assertEqual(ch['agency']['direction'], 'TIGHTENED')
        self.assertEqual(ch['direct']['direction'], 'UNCHANGED')
        self.assertIn('代销: 限10元/日 ➔ 限5元/日', ch['summary'])
        self.assertIn('直销: 维持限100元/日', ch['summary'])

    def test_live_resumption_with_stale_announcement_uses_today_and_list_url(self):
        """实盘从暂停申购恢复为正向限额但 F10 公告超过 7 天前时，应使用当日日期并链接至公告列表页"""
        old_map = {
            '270042': {
                'code': '270042',
                'name': '广发纳斯达克100ETF联接人民币(QDII)A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '暂停申购',
                'daily_limit': 0,
                'direct_limit_status': '暂停申购',
                'direct_daily_limit': 0,
                'limit_announcement_id': 'AN202611261832048804',
                'announcement_pub_date': '2026-11-26',
            }
        }
        new_list = [
            {
                'code': '270042',
                'name': '广发纳斯达克100ETF联接人民币(QDII)A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限5元/日',
                'daily_limit': 5,
                'direct_limit_status': '限5元/日',
                'direct_daily_limit': 5,
                'limit_announcement_id': 'AN202611261832048804',
                'announcement_pub_date': '2026-11-26',
                'announcement_title': '关于继续暂停申购业务的提示性公告',
            }
        ]
        changes = diff_fund_limits(old_map, new_list, today_str='2026-12-04')
        self.assertEqual(len(changes), 1)
        ch = changes[0]
        self.assertEqual(ch['date'], '2026-12-04')
        self.assertEqual(ch['effective_date'], '2026-12-04')
        self.assertEqual(ch['announcement_url'], 'https://fundf10.eastmoney.com/jjgg_270042.html')
        self.assertIsNone(ch['announcement_id'])
        self.assertEqual(ch['notice_title'], '')

    def test_find_substitutes_ranks_unlimited_above_capped(self):
        """无限额“开放申购”(daily_limit=None) 标的在平替排序中应排在限额标的前面，不得被当作 0"""
        funds = [
            {
                'code': '019441',
                'name': '万家纳指A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限5元/日',
                'daily_limit': 5,
                'direct_limit_status': '限5元/日',
                'direct_daily_limit': 5,
                'mgmt_fee': 0.005, 'custody_fee': 0.0015, 'sales_fee': 0.0, 'score': 80
            },
            {
                'code': '000834',
                'name': '大成纳指A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '限100元/日',
                'daily_limit': 100,
                'direct_limit_status': '限100元/日',
                'direct_daily_limit': 100,
                'mgmt_fee': 0.005, 'custody_fee': 0.0015, 'sales_fee': 0.0, 'score': 90
            },
            {
                'code': '099999',
                'name': '测试无限额纳指A',
                'index_type': '纳斯达克100',
                'share_class': 'A',
                'limit_status': '开放申购',
                'daily_limit': None,
                'direct_limit_status': '开放申购',
                'direct_daily_limit': None,
                'mgmt_fee': 0.006, 'custody_fee': 0.0015, 'sales_fee': 0.0, 'score': 75
            }
        ]
        subs = find_substitutes(funds[0], funds, max_count=2)
        self.assertEqual(subs[0]['code'], '099999')
        self.assertGreater(subs[0]['max_quota'], subs[1]['max_quota'])

    def test_live_resumption_single_channel_with_unoffered_agency_none_limit(self):
        """代销未开通(daily_limit=None)且直销由暂停恢复限5元/日，旧公告>7天时仍应记录当日生效并指向公告列表页"""
        old_map = {
            '021778': {
                'code': '021778',
                'name': '广发纳指100ETF联接(QDII)人民币F',
                'index_type': '纳斯达克100',
                'share_class': 'F',
                'limit_status': '未开通代销',
                'daily_limit': None,
                'direct_limit_status': '暂停申购',
                'direct_daily_limit': 0,
                'limit_announcement_id': 'AN202611261832048804',
                'announcement_pub_date': '2026-11-26',
            }
        }
        new_list = [
            {
                'code': '021778',
                'name': '广发纳指100ETF联接(QDII)人民币F',
                'index_type': '纳斯达克100',
                'share_class': 'F',
                'limit_status': '未开通代销',
                'daily_limit': 0,
                'direct_limit_status': '限5元/日',
                'direct_daily_limit': 5,
                'limit_announcement_id': 'AN202611261832048804',
                'announcement_pub_date': '2026-11-26',
            }
        ]
        changes = diff_fund_limits(old_map, new_list, today_str='2026-12-04')
        self.assertEqual(len(changes), 1)
        ch = changes[0]
        self.assertEqual(ch['date'], '2026-12-04')
        self.assertEqual(ch['announcement_url'], 'https://fundf10.eastmoney.com/jjgg_021778.html')
        self.assertIsNone(ch['announcement_id'])

    def test_update_limit_changes_refreshes_stale_substitutes(self):
        """update_limit_changes_file 应同步刷新已有历史条目中的平替标的额度，防止展示过期的开放申购状态"""
        with tempfile.TemporaryDirectory() as tmpdir:
            old_f_path = os.path.join(tmpdir, 'funds_old.json')
            ch_f_path = os.path.join(tmpdir, 'limit_changes.json')

            funds_now = [
                {
                    'code': '270042', 'name': '广发纳指A', 'index_type': '纳斯达克100', 'share_class': 'A',
                    'limit_status': '限5元/日', 'daily_limit': 5,
                    'direct_limit_status': '限5元/日', 'direct_daily_limit': 5,
                    'mgmt_fee': 0.008, 'custody_fee': 0.0025, 'sales_fee': 0.0, 'score': 80
                },
                {
                    'code': '022525', 'name': '天弘纳指D', 'index_type': '纳斯达克100', 'share_class': 'D',
                    'limit_status': '限100元/日', 'daily_limit': 100,
                    'direct_limit_status': '限100元/日', 'direct_daily_limit': 100,
                    'mgmt_fee': 0.006, 'custody_fee': 0.002, 'sales_fee': 0.0, 'score': 82
                },
                {
                    'code': '021000', 'name': '南方纳指I', 'index_type': '纳斯达克100', 'share_class': 'I',
                    'limit_status': '未开通代销', 'daily_limit': 0,
                    'direct_limit_status': '限200元/日', 'direct_daily_limit': 200,
                    'mgmt_fee': 0.005, 'custody_fee': 0.0016, 'sales_fee': 0.0, 'score': 85
                }
            ]
            with open(old_f_path, 'w', encoding='utf-8') as f:
                json.dump(funds_now, f)

            from datetime import datetime, timezone, timedelta
            today_str = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
            stale_changes = {
                'last_updated': f'{today_str}T08:00:00',
                'today_date': today_str,
                'today_count': 1,
                'recent_7d_count': 1,
                'total_monitored': 3,
                'history': [
                    {
                        'date': today_str,
                        'effective_date': today_str,
                        'code': '270042',
                        'name': '广发纳指A',
                        'change_type': 'RELAXED',
                        'substitutes': [
                            {'code': '022525', 'limit_status': '开放申购', 'direct_limit_status': '开放申购', 'max_quota': 999999999.0}
                        ]
                    }
                ]
            }
            with open(ch_f_path, 'w', encoding='utf-8') as f:
                json.dump(stale_changes, f)

            result, _ = update_limit_changes_file(funds_now, old_funds_path=old_f_path, changes_path=ch_f_path)
            subs = result['history'][0]['substitutes']
            self.assertEqual(subs[0]['code'], '021000')
            sub_022525 = next(s for s in subs if s['code'] == '022525')
            self.assertEqual(sub_022525['limit_status'], '限100元/日')
            self.assertEqual(sub_022525['daily_limit'], 100)

    def test_update_limit_changes_backfills_official_announcement_url(self):
        """当日实盘恢复先记录列表页占位链接(announcement_id=None)，后续同日正式公告入库时应自动回填直达链接与标题"""
        with tempfile.TemporaryDirectory() as tmpdir:
            ch_f_path = os.path.join(tmpdir, 'limit_changes.json')
            old_f_path = os.path.join(tmpdir, 'funds_old.json')

            from datetime import datetime, timezone, timedelta
            today_str = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')

            funds_now = [
                {
                    'code': '270042', 'name': '广发纳指A', 'index_type': '纳斯达克100', 'share_class': 'A',
                    'limit_status': '限5元/日', 'daily_limit': 5,
                    'direct_limit_status': '限5元/日', 'direct_daily_limit': 5,
                    'limit_announcement_id': 'AN202612041832362004',
                    'announcement_pub_date': today_str,
                    'effective_date': today_str,
                    'announcement_url': 'https://data.eastmoney.com/notices/detail/270042/AN202612041832362004.html',
                    'announcement_title': '关于广发纳指100恢复申购业务的公告',
                    'mgmt_fee': 0.008, 'custody_fee': 0.0025, 'sales_fee': 0.0, 'score': 80
                }
            ]
            with open(old_f_path, 'w', encoding='utf-8') as f:
                json.dump(funds_now, f)

            placeholder_changes = {
                'last_updated': f'{today_str}T08:47:00',
                'today_date': today_str,
                'today_count': 1,
                'recent_7d_count': 1,
                'total_monitored': 1,
                'history': [
                    {
                        'date': today_str,
                        'effective_date': today_str,
                        'code': '270042',
                        'name': '广发纳指A',
                        'change_type': 'RELAXED',
                        'announcement_id': None,
                        'announcement_url': 'https://fundf10.eastmoney.com/jjgg_270042.html',
                        'notice_title': '',
                        'substitutes': []
                    }
                ]
            }
            with open(ch_f_path, 'w', encoding='utf-8') as f:
                json.dump(placeholder_changes, f)

            result, _ = update_limit_changes_file(funds_now, old_funds_path=old_f_path, changes_path=ch_f_path)
            entry = result['history'][0]
            self.assertEqual(entry['announcement_id'], 'AN202612041832362004')
            self.assertEqual(entry['announcement_url'], 'https://data.eastmoney.com/notices/detail/021778/AN202612041832362004.html' if entry['code'] == '021778' else 'https://data.eastmoney.com/notices/detail/270042/AN202612041832362004.html')
            self.assertEqual(entry['notice_title'], '关于广发纳指100恢复申购业务的公告')

    def test_update_limit_changes_chains_same_day_before_status(self):
        """同日先发生 暂停申购->限5元/日，后续正式公告落地修正为 限5元/日->限200元/日 时，应自动串联为 暂停申购->限200元/日"""
        with tempfile.TemporaryDirectory() as tmpdir:
            ch_f_path = os.path.join(tmpdir, 'limit_changes.json')
            old_f_path = os.path.join(tmpdir, 'funds_old.json')

            from datetime import datetime, timezone, timedelta
            today_str = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')

            funds_old = [
                {
                    'code': '021778', 'name': '广发纳指F', 'index_type': '纳斯达克100', 'share_class': 'F',
                    'limit_status': '未开通代销', 'daily_limit': 0,
                    'direct_limit_status': '限5元/日', 'direct_daily_limit': 5,
                    'mgmt_fee': 0.008, 'custody_fee': 0.0025, 'sales_fee': 0.0013, 'score': 80
                }
            ]
            funds_new = [
                {
                    'code': '021778', 'name': '广发纳指F', 'index_type': '纳斯达克100', 'share_class': 'F',
                    'limit_status': '未开通代销', 'daily_limit': 0,
                    'direct_limit_status': '限200元/日', 'direct_daily_limit': 200,
                    'limit_announcement_id': 'AN202612041832362004',
                    'announcement_pub_date': today_str,
                    'effective_date': today_str,
                    'announcement_url': 'https://data.eastmoney.com/notices/detail/021778/AN202612041832362004.html',
                    'announcement_title': '关于广发纳指100恢复申购业务的公告',
                    'mgmt_fee': 0.008, 'custody_fee': 0.0025, 'sales_fee': 0.0013, 'score': 80
                }
            ]
            with open(old_f_path, 'w', encoding='utf-8') as f:
                json.dump(funds_old, f)

            earlier_today = {
                'last_updated': f'{today_str}T08:47:00',
                'today_date': today_str,
                'today_count': 1,
                'recent_7d_count': 1,
                'total_monitored': 1,
                'history': [
                    {
                        'date': today_str,
                        'effective_date': today_str,
                        'code': '021778',
                        'name': '广发纳指F',
                        'change_type': 'RELAXED',
                        'agency': {
                            'before_status': '未开通代销', 'after_status': '未开通代销',
                            'before_limit': 0, 'after_limit': 0, 'direction': 'UNCHANGED'
                        },
                        'direct': {
                            'before_status': '暂停申购', 'after_status': '限5元/日',
                            'before_limit': 0, 'after_limit': 5, 'direction': 'RELAXED'
                        },
                        'summary': '代销: 维持未开通代销；直销: 暂停申购 ➔ 限5元/日',
                        'announcement_id': None,
                        'announcement_url': 'https://fundf10.eastmoney.com/jjgg_021778.html',
                        'substitutes': []
                    }
                ]
            }
            with open(ch_f_path, 'w', encoding='utf-8') as f:
                json.dump(earlier_today, f)

            result, _ = update_limit_changes_file(funds_new, old_funds_path=old_f_path, changes_path=ch_f_path)
            self.assertEqual(len(result['history']), 1)
            entry = result['history'][0]
            self.assertEqual(entry['direct']['before_status'], '暂停申购')
            self.assertEqual(entry['direct']['before_limit'], 0)
            self.assertEqual(entry['direct']['after_status'], '限200元/日')
            self.assertEqual(entry['direct']['after_limit'], 200)
            self.assertEqual(entry['summary'], '代销: 维持未开通代销；直销: 暂停申购 ➔ 限200元/日')
            self.assertEqual(entry['announcement_id'], 'AN202612041832362004')

    def test_update_limit_changes_drops_intraday_net_zero_flip_flop(self):
        """同日早盘误判 暂停申购->限5元/日 后回退为 暂停申购，日内净变动为零，应自动清除虚假记录"""
        with tempfile.TemporaryDirectory() as tmpdir:
            ch_f_path = os.path.join(tmpdir, 'limit_changes.json')
            old_f_path = os.path.join(tmpdir, 'funds_old.json')

            from datetime import datetime, timezone, timedelta
            today_str = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')

            funds_old = [
                {
                    'code': '021778', 'name': '广发纳指F', 'index_type': '纳斯达克100', 'share_class': 'F',
                    'limit_status': '未开通代销', 'daily_limit': 0,
                    'direct_limit_status': '限5元/日', 'direct_daily_limit': 5,
                }
            ]
            funds_new = [
                {
                    'code': '021778', 'name': '广发纳指F', 'index_type': '纳斯达克100', 'share_class': 'F',
                    'limit_status': '未开通代销', 'daily_limit': 0,
                    'direct_limit_status': '暂停申购', 'direct_daily_limit': 0,
                }
            ]
            with open(old_f_path, 'w', encoding='utf-8') as f:
                json.dump(funds_old, f)

            earlier_today = {
                'last_updated': f'{today_str}T08:47:00',
                'today_date': today_str,
                'today_count': 1,
                'recent_7d_count': 1,
                'total_monitored': 1,
                'history': [
                    {
                        'date': today_str,
                        'effective_date': today_str,
                        'code': '021778',
                        'name': '广发纳指F',
                        'change_type': 'RELAXED',
                        'agency': {
                            'before_status': '未开通代销', 'after_status': '未开通代销',
                            'before_limit': 0, 'after_limit': 0, 'direction': 'UNCHANGED'
                        },
                        'direct': {
                            'before_status': '暂停申购', 'after_status': '限5元/日',
                            'before_limit': 0, 'after_limit': 5, 'direction': 'RELAXED'
                        },
                        'summary': '代销: 维持未开通代销；直销: 暂停申购 ➔ 限5元/日',
                        'substitutes': []
                    }
                ]
            }
            with open(ch_f_path, 'w', encoding='utf-8') as f:
                json.dump(earlier_today, f)

            result, _ = update_limit_changes_file(funds_new, old_funds_path=old_f_path, changes_path=ch_f_path)
            self.assertEqual(len(result['history']), 0)
            self.assertEqual(result['today_count'], 0)


if __name__ == '__main__':
    unittest.main()

