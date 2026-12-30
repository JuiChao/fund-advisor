#!/usr/bin/env python3
"""
基金数据抓取脚本
从天天基金网抓取最新数据，生成 public/data/funds.json
用法: python scraper/scrape.py
"""
import re
import json
import time
import sys
import os
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from bs4 import BeautifulSoup

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from fsm import FinancialEventFSM

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Referer': 'https://fund.eastmoney.com/',
}
DELAY = 0.5  # 每步请求间隔秒数（平衡抓取性能与稳定性）
MAX_RETRIES = 3  # 单次请求最大重试次数
RETRY_BACKOFF = 2  # 重试间隔倍数（秒）


def fetch_with_retry(url, timeout=15):
    """带重试的 HTTP 请求"""
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            resp.encoding = 'utf-8'
            if resp.status_code == 200:
                return resp
            print(f'    [重试 {attempt}/{MAX_RETRIES}] HTTP {resp.status_code} for {url}')
        except Exception as e:
            last_err = e
            print(f'    [重试 {attempt}/{MAX_RETRIES}] {e} for {url}')
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_BACKOFF * attempt)
    raise last_err or Exception(f'请求失败: {url}')


def calc_volatility(nwt_data):
    """从日净值序列计算年化波动率
    nwt_data: [{'x': timestamp_ms, 'y': nav}, ...]
    返回: 年化波动率（如 0.22 表示 22%），不足60条数据返回 None
    """
    if not nwt_data or len(nwt_data) < 60:
        return None
    # 取最近1年的数据计算
    latest_ts = nwt_data[-1]['x']
    one_year_ms = int(365.25 * 24 * 3600 * 1000)
    ts_cutoff = latest_ts - one_year_ms
    recent = [d for d in nwt_data if d['x'] >= ts_cutoff]
    if len(recent) < 30:
        recent = nwt_data[-252:]  # 回退到最近252条（约1年交易日）

    # 计算日收益率
    daily_returns = []
    for i in range(1, len(recent)):
        prev_nav = recent[i - 1]['y']
        curr_nav = recent[i]['y']
        if prev_nav > 0 and curr_nav > 0:
            daily_returns.append(curr_nav / prev_nav - 1)

    if len(daily_returns) < 20:
        return None

    # 年化波动率 = 日收益率标准差 × sqrt(252)
    n = len(daily_returns)
    mean_r = sum(daily_returns) / n
    variance = sum((r - mean_r) ** 2 for r in daily_returns) / (n - 1)
    daily_vol = variance ** 0.5
    annual_vol = daily_vol * (252 ** 0.5)

    # 合理性检查：波动率应在 0.05-0.8 之间
    if 0.05 <= annual_vol <= 0.8:
        return round(annual_vol, 4)
    return None

# 兜底数据文件路径
FALLBACK = os.path.join(os.path.dirname(__file__), '..', 'data', 'funds_fallback.json')
# 输出路径
OUTPUT = os.path.join(os.path.dirname(__file__), '..', 'public', 'data', 'funds.json')

def load_fallback():
    """加载兜底数据"""
    with open(FALLBACK, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return {item['code']: item for item in data}


# 全量标的池：从 data/funds_fallback.json 自动提取（涵盖A/C/D/E/I全量份额）
_FB_DATA = load_fallback()
FUND_LIST = [
    (item['code'], item['index_type'])
    for item in sorted(_FB_DATA.values(), key=lambda x: (0 if x.get('index_type') == '纳斯达克100' else 1, x.get('family_id', ''), x['code']))
]


def scrape_fund_page(code):
    """从基金主页抓取"""
    url = f'https://fund.eastmoney.com/{code}.html'
    try:
        resp = fetch_with_retry(url)
        text = resp.text
        data = {}

        m = re.search(r'年化跟踪误差.*?(\d+\.\d+)%', text)
        if m: data['tracking_error'] = float(m.group(1)) / 100

        m = re.search(r'规模.*?(\d+\.\d+)\s*亿元', text)
        if m: data['scale'] = float(m.group(1))

        # 使用 pingzhongdata/{code}.js 提取精准的收益率和成立日期
        pz_url = f'http://fund.eastmoney.com/pingzhongdata/{code}.js'
        pz_resp = fetch_with_retry(pz_url)
        pz_text = pz_resp.text

        # 基金名称：使用 fS_name（权威来源）
        m_name = re.search(r'fS_name\s*=\s*"([^"]+)"', pz_text)
        if m_name:
            data['name'] = m_name.group(1)

        # 近1年涨跌幅：使用官方 syl_1n（最准确）
        m1 = re.search(r'syl_1n\s*=\s*"([^"]+)"', pz_text)
        if m1 and m1.group(1):
            data['return_1yr'] = float(m1.group(1)) / 100

        # 成立日期 + 年化波动率：从 Data_netWorthTrend 获取
        m_nwt = re.search(r'var Data_netWorthTrend\s*=\s*(\[.*?\]);', pz_text)
        if m_nwt:
            import json as _json
            from datetime import datetime as _dt, timezone as _tz, timedelta as _td
            _tz8 = _tz(_td(hours=8))
            nwt = _json.loads(m_nwt.group(1))
            if nwt:
                data['inception_date'] = _dt.fromtimestamp(
                    nwt[0]['x'] / 1000, tz=_tz8).strftime('%Y-%m-%d')
                # 从日净值序列计算年化波动率
                vol = calc_volatility(nwt)
                if vol is not None:
                    data['volatility'] = vol

        # 近3年 & 成立以来涨跌幅：使用 Data_ACWorthTrend（累计净值）
        # 累计净值已包含分红再投资，不受基金拆分/分红影响
        m_ac = re.search(r'var Data_ACWorthTrend\s*=\s*(\[.*?\]);', pz_text)
        if m_ac:
            import json as _json
            from datetime import datetime as _dt, timezone as _tz, timedelta as _td
            _tz8 = _tz(_td(hours=8))
            act = _json.loads(m_ac.group(1))
            if act:
                first_ac = act[0][1]
                last_ac = act[-1][1]
                inception_ts = act[0][0]
                latest_ts = act[-1][0]

                # 成立以来涨跌幅
                data['return_since'] = (last_ac / first_ac) - 1

                # 近3年涨跌幅
                ts_3y = latest_ts - int(3 * 365.25 * 24 * 3600 * 1000)
                if ts_3y >= inception_ts:
                    pt_3y = min(act, key=lambda d: abs(d[0] - ts_3y))
                    data['return_3yr'] = (last_ac / pt_3y[1]) - 1
                else:
                    data['return_3yr'] = None

        # 晨星评级：通过 class="jjpjX" 精准提取（X为1-5）
        m = re.search(r'jjpj(\d)', text)
        if m:
            data['morningstar'] = int(m.group(1))
        else:
            data['morningstar'] = 0

        # 限额限购解析
        # 1. 检查是否为直销专属 / 尚未开通天天基金代销
        is_sale_false = 'fundIsSale = false' in text
        not_agency = ('尚未开通天天基金代销' in text) or ('不开放购买' in text and 'fundBuyStatus = "4"' in text)
        if is_sale_false or not_agency:
            data['daily_limit'] = 0
            data['limit_status'] = '未开通代销'
            return data

        # 优先使用天天基金官方页面底层状态变量 fundBuyStatus（权威第一信源）："4"=暂停申购, "1"=开放/限额
        m_buy = re.search(r'var\s+fundBuyStatus\s*=\s*"([^"]+)"', text)
        buy_code = m_buy.group(1) if m_buy else None

        sg_status = re.search(r'申购状态.*?>(暂停申购|限大额|开放申购)', text)
        limit_match = re.search(r'(?:单日累计购买上限|购买上限|单日上限|限额)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*元', text)

        if buy_code == '4' or (sg_status and sg_status.group(1) == '暂停申购'):
            data['daily_limit'] = 0
            data['limit_status'] = '暂停申购'
        elif limit_match:
            dl = int(float(limit_match.group(1)))
            data['daily_limit'] = dl
            data['limit_status'] = f'限{dl}元/日'
        elif sg_status and sg_status.group(1) == '限大额':
            data['daily_limit'] = 0
            data['limit_status'] = '限大额'
        elif '暂停申购' in text:
            data['daily_limit'] = 0
            data['limit_status'] = '暂停申购'
        else:
            data['daily_limit'] = None
            data['limit_status'] = '正常'

        return data
    except Exception as e:
        print(f'  [WARN] 抓取 {code} 主页失败: {e}')
        return {}


def scrape_f10_page(code):
    """从 f10 基本概况页抓取详细信息"""
    url = f'https://fundf10.eastmoney.com/jbgk_{code}.html'
    try:
        resp = fetch_with_retry(url)
        soup = BeautifulSoup(resp.text, 'html.parser')
        data = {}

        # 解析所有 table.info 中的 th-td 对
        fields = {}
        for table in soup.find_all('table', class_='info'):
            for row in table.find_all('tr'):
                ths = row.find_all('th')
                tds = row.find_all('td')
                for i, th in enumerate(ths):
                    td = tds[i] if i < len(tds) else None
                    if td:
                        label = th.get_text(strip=True)
                        # 优先取链接文本
                        links = td.find_all('a')
                        value = ', '.join(a.get_text(strip=True) for a in links) if links else td.get_text(strip=True)
                        fields[label] = value

        # 映射到数据字段
        if '基金全称' in fields:
            data['full_name'] = fields['基金全称']
        if '基金类型' in fields:
            data['fund_type'] = fields['基金类型']
        if '基金管理人' in fields:
            data['manager_company'] = fields['基金管理人']
        if '基金托管人' in fields:
            data['custodian'] = fields['基金托管人']
        if '基金经理人' in fields:
            data['fund_manager'] = fields['基金经理人']
        if '业绩比较基准' in fields:
            data['benchmark'] = fields['业绩比较基准']
        if '跟踪标的' in fields:
            data['tracking_index'] = fields['跟踪标的']
        if '成立来分红' in fields:
            data['dividend_info'] = fields['成立来分红']
        if '最高认购费率' in fields:
            m = re.search(r'(\d+\.\d+)%', fields['最高认购费率'])
            if m:
                data['purchase_fee'] = float(m.group(1)) / 100
        if '销售服务费率' in fields:
            m = re.search(r'(\d+\.\d+)%', fields['销售服务费率'])
            if m:
                data['sales_fee'] = float(m.group(1)) / 100
        if '发行日期' in fields:
            m = re.search(r'(\d{4})年(\d{2})月(\d{2})日', fields['发行日期'])
            if m:
                data['issue_date'] = f'{m.group(1)}-{m.group(2)}-{m.group(3)}'

        return data
    except Exception as e:
        print(f'  [WARN] 抓取 {code} f10页失败: {e}')
        return {}


def scrape_fee_page(code):
    """从费率详情页抓取，精准解析运作费用表格与优惠费率"""
    url = f'https://fundf10.eastmoney.com/jjfl_{code}.html'
    try:
        resp = fetch_with_retry(url)
        soup = BeautifulSoup(resp.text, 'html.parser')
        data = {}

        for td in soup.find_all(['td', 'th']):
            txt = td.get_text(strip=True)
            if txt in ['管理费率', '托管费率', '销售服务费率']:
                next_td = td.find_next_sibling('td')
                if next_td:
                    val_txt = next_td.get_text(strip=True)
                    m = re.search(r'(\d+(?:\.\d+)?)%', val_txt)
                    if m:
                        val = float(m.group(1)) / 100
                        if txt == '管理费率': data['mgmt_fee'] = val
                        elif txt == '托管费率': data['custody_fee'] = val
                        elif txt == '销售服务费率': data['sales_fee'] = val
                    elif '---' in val_txt or '-' in val_txt:
                        if txt == '销售服务费率': data['sales_fee'] = 0.0

        # 前端申购费解析
        m_pur = re.search(r'申购费率.*?(\d+(?:\.\d+)?)%', resp.text)
        if m_pur:
            data['purchase_fee'] = float(m_pur.group(1)) / 100

        return data
    except Exception as e:
        print(f'  [WARN] 抓取 {code} 费率页失败: {e}')
        return {}


def is_quota_announcement_title(title):
    """
    智能判定公告标题是否涉及大额申购/限额/暂停/恢复等额度变更业务
    支持连续关键词以及基金公司常用的倒装句式（如“关于暂停[基金名称]申购业务的公告”）
    """
    if not title:
        return False
    # 1. 连续关键词
    keywords = [
        '大额申购', '暂停大额', '暂停申购', '限制大额', '调整大额', '限制申购',
        '申购业务上限', '金额限制', '限额申购',
        '恢复申购', '恢复大额', '恢复办理', '取消限额', '取消大额', '取消上限', '取消申购上限',
        '直销电子交易平台', '直销渠道', '直销柜台',
    ]
    if any(k in title for k in keywords):
        return True
    # 2. 跨字倒装句式正则匹配（如“关于暂停...申购...业务”、“关于调整...限额”等）
    patterns = [
        r'暂停\S{0,50}?申购',
        r'恢复\S{0,50}?申购',
        r'调整\S{0,50}?申购',
        r'限制\S{0,50}?申购',
        r'调整\S{0,50}?限额',
        r'暂停\S{0,50}?大额',
        r'恢复\S{0,50}?大额',
        r'取消\S{0,50}?限额',
        r'取消\S{0,50}?上限',
        r'恢复\S{0,50}?定期定额',
        r'暂停\S{0,50}?定期定额',
    ]
    return any(re.search(p, title) for p in patterns)


def extract_title_share_classes(title):
    """从公告标题中提取所有明确提及的份额类别字母（支持任意 [A-Z] 份额及 A、C类 / A/C类 组合写法），排除 ETF/QDII/LOF 等英文缩写"""
    if not title:
        return set()
    classes = set()
    for grp in re.findall(r'(?<![A-Za-z])([A-Z](?:\s*[、/，,和及与]\s*[A-Z])*)\s*(?:类|份额|端)', title):
        classes.update(re.findall(r'[A-Z]', grp))
    return classes


def _is_announcement_older_than_days(limit_data, days=1):
    """判断公告发布/生效日期是否早于当前北京时间超过 days 天（未来生效公告绝不算陈旧）"""
    if not isinstance(limit_data, dict):
        return False
    from datetime import datetime, timezone, timedelta
    tz_bj = timezone(timedelta(hours=8))
    today_bj = datetime.now(tz_bj).date()
    eff_str = limit_data.get('effective_date')
    if eff_str:
        try:
            eff_dt = datetime.strptime(str(eff_str)[:10], '%Y-%m-%d').date()
            if eff_dt >= today_bj or (today_bj - eff_dt).days <= days:
                return False
        except Exception:
            pass
    pub_str = limit_data.get('announcement_pub_date')
    if not pub_str:
        aid = limit_data.get('limit_announcement_id') or ''
        m = re.match(r'^AN(\d{4})(\d{2})(\d{2})', str(aid))
        if m:
            pub_str = f'{m.group(1)}-{m.group(2)}-{m.group(3)}'
    if not pub_str:
        return False
    try:
        pub_dt = datetime.strptime(str(pub_str)[:10], '%Y-%m-%d').date()
        return (today_bj - pub_dt).days > days
    except Exception:
        return False


def _is_excluded_announcement_title(title):
    """排除节假日休市、纯美元份额、纯总规模上限等非单日人民币限额公告"""
    if not title:
        return True
    if any(k in title for k in ['节假日', '非交易日', '休市', '主要投资市场节假日']):
        return True
    if any(k in title for k in ['美元份额', '美元现汇', '美元现钞']) and '人民币' not in title:
        return True
    if any(k in title for k in ['取消总规模上限', '总规模上限', '规模上限', '总规模']) and '大额' not in title and '限额' not in title:
        return True
    return False


_LAST_PAGE_STATUS = {}


def scrape_limit_announcement(code):
    """从基金公告中提取直销与代销渠道限购信息"""
    try:
        # 获取公告列表（需要特殊 Referer）
        ann_headers = {**HEADERS, 'Referer': 'https://fundf10.eastmoney.com/'}
        url = f'http://api.fund.eastmoney.com/f10/JJGG?callback=jQuery&fundcode={code}&pageIndex=1&pageSize=30&type=0'
        resp = requests.get(url, headers=ann_headers, timeout=15)
        resp.encoding = 'utf-8'
        m = re.search(r'jQuery\((.*)\)', resp.text, re.DOTALL)
        if not m:
            return {}
        data = json.loads(m.group(1))

        # 查找最新的限购相关公告（标题关键词与正则跨句匹配）
        target_ann_id = None
        target_pub_date = None
        # 根据当前基金份额类型，动态排除其他互斥份额（含 T类 等任意 [A-Z] 份额）的专属公告
        fallback_item = _FB_DATA.get(code, {})
        my_class = (fallback_item.get('share_class') or '').upper()
        target_title = ''
        for item in data.get('Data', []):
            title = item.get('TITLE', '')

            # 通用 [A-Z] 份额隔离：若标题明确指明了特定份额，必须包含本份额才采纳
            title_classes = extract_title_share_classes(title)
            if title_classes:
                if my_class:
                    if my_class not in title_classes:
                        continue
                else:
                    if not (title_classes & {'A', 'C'}):
                        continue

            # 排除节假日/休市临时暂停、纯美元份额及纯总规模上限公告
            if _is_excluded_announcement_title(title):
                continue
            
            if is_quota_announcement_title(title):
                target_ann_id = item.get('ID')
                target_title = title
                target_pub_date = item.get('PUBLISHDATEDesc') or (item.get('PUBLISHDATE')[:10] if item.get('PUBLISHDATE') else None)
                break

        if not target_ann_id:
            return {}

        # 双源获取公告全文：优先使用 JSON API，若失败或被重置则自动回退下载东财官方 PDF 原件提取
        content = ''
        try:
            ann_url = f'https://np-cnotice-fund.eastmoney.com/api/content/ann?art_code={target_ann_id}&client_source=fund_pc&page_index=1&page_size=1'
            ann_resp = requests.get(ann_url, headers=HEADERS, timeout=8)
            ann_resp.encoding = 'utf-8'
            ann_data = ann_resp.json()
            content = ann_data.get('data', {}).get('notice_content', '') or ann_data.get('data', {}).get('list', [{}])[0].get('content', '')
        except Exception:
            pass

        if not content:
            try:
                pdf_url = f'http://pdf.dfcfw.com/pdf/H2_{target_ann_id}_1.pdf'
                pr = requests.get(pdf_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=15)
                if pr.status_code == 200:
                    import io
                    from pypdf import PdfReader
                    pdf = PdfReader(io.BytesIO(pr.content))
                    content = '\n'.join(p.extract_text() or '' for p in pdf.pages)
            except Exception:
                pass

        # 提取公告正文中的生效起始日 (以实际公告内容为准，兼容表格折行与带空格格式)
        effective_date = None
        if content:
            m_eff = re.search(r'(?:调整|暂停|恢复|限制|开通|开展)?\s*(?:大额)?\s*(?:申购|定期定额|定投|投资|业务|相关)?\s*(?:的)?\s*起\s*(?:始日)?\s*[:：\s]*(\d{4})\s*[年\-\/]\s*(\d{1,2})\s*[月\-\/]\s*(\d{1,2})\s*[日]?', content)
            if m_eff:
                effective_date = f'{m_eff.group(1)}-{int(m_eff.group(2)):02d}-{int(m_eff.group(3)):02d}'
            else:
                m_eff2 = re.search(r'(?:自|从|将于|决定于|于)\s*(\d{4})\s*[年\-\/]\s*(\d{1,2})\s*[月\-\/]\s*(\d{1,2})\s*[日]?\s*起', content)
                if m_eff2:
                    effective_date = f'{m_eff2.group(1)}-{int(m_eff2.group(2)):02d}-{int(m_eff2.group(3)):02d}'
                else:
                    m_eff3 = re.search(r'(?:起始日|生效日|开始日)[：:\s]*(\d{4})\s*[年\-\/]\s*(\d{1,2})\s*[月\-\/]\s*(\d{1,2})\s*[日]?', content)
                    if m_eff3:
                        effective_date = f'{m_eff3.group(1)}-{int(m_eff3.group(2)):02d}-{int(m_eff3.group(3)):02d}'
                    else:
                        m_eff4 = re.search(r'公告(?:送出)?日期[：:\s]*(\d{4})\s*[年\-\/]\s*(\d{1,2})\s*[月\-\/]\s*(\d{1,2})\s*[日]?', content)
                        if m_eff4:
                            effective_date = f'{m_eff4.group(1)}-{int(m_eff4.group(2)):02d}-{int(m_eff4.group(3)):02d}'
        if not effective_date:
            effective_date = target_pub_date

        ann_detail_url = f"https://data.eastmoney.com/notices/detail/{code}/{target_ann_id}.html" if target_ann_id else f"https://fundf10.eastmoney.com/jjgg_{code}.html"

        if not content:
            return {
                'limit_announcement_id': target_ann_id,
                'effective_date': effective_date,
                'announcement_pub_date': target_pub_date,
                'announcement_url': ann_detail_url,
                'announcement_title': target_title
            }

        # 清理 HTML 标签，保留空格用于正则匹配
        text_norm = re.sub(r'<[^>]+>', ' ', content)
        text_norm = re.sub(r'[\n\r\t\xa0\u3000]+', ' ', text_norm)
        text_norm = re.sub(r'\s+', ' ', text_norm)

        result = {
            'direct_daily_limit': None,
            'direct_limit_status': None,
            'limit_announcement_id': target_ann_id,
            'effective_date': effective_date,
            'announcement_pub_date': target_pub_date,
            'announcement_url': ann_detail_url,
            'announcement_title': target_title
        }

        # === 核心解析：使用金融事件槽位有限状态机 (Financial Slot-Filling FSM) ===
        fsm_res = FinancialEventFSM.parse_announcement(
            content=content,
            title=target_title,
            fund_code=code,
            share_class=my_class,
            ann_id=target_ann_id
        )
        result['is_direct_explicit'] = fsm_res.is_direct_explicit
        result['agency_daily_limit'] = fsm_res.agency_daily_limit
        result['agency_limit_status'] = fsm_res.agency_limit_status
        result['is_agency_explicit'] = fsm_res.is_agency_explicit
        result['quota_sharing'] = fsm_res.quota_sharing
        result['quota_shared_desc'] = fsm_res.quota_shared_desc

        if fsm_res.direct_daily_limit is not None or fsm_res.direct_limit_status is not None:
            result['direct_daily_limit'] = fsm_res.direct_daily_limit
            result['direct_limit_status'] = fsm_res.direct_limit_status
            return result

        # === 优先匹配直销专属暂停公告（如华夏标普：在华夏直销电子交易平台暂停申购业务） ===
        # 注意：排除“暂停大额申购”（大额限制不等于完全暂停）
        if (re.search(r'在(?:本公司)?直销(?:电子交易平台|机构|渠道)?(?:暂停|停止)(?:办理)?(?:本基金)?.*?(?<!大额)申购', text_norm) or \
            re.search(r'暂停(?:在)?(?:本公司)?直销(?:电子交易平台|机构|渠道)?.*?(?<!大额)申购', text_norm) or \
            re.search(r'直销(?:电子交易平台|机构|渠道)?暂停(?<!大额)申购', text_norm)) and \
           not re.search(r'直销.*?暂停大额申购', text_norm):
            result['direct_daily_limit'] = 0
            result['direct_limit_status'] = '暂停申购'
            return result

        # === 优先匹配份额专属暂停公告（如天弘：A份额、C份额暂停申购） ===
        # 注意：必须是完全“暂停申购”，排除“暂停大额申购”或仅暂停美元份额的公告
        if my_class and '大额' not in target_title:
            if target_title and re.search(rf'{my_class}\s*(?:类|份额).*?暂停(?<!大额)申购', target_title):
                result['direct_daily_limit'] = 0
                result['direct_limit_status'] = '暂停申购'
                return result
            m_susp = re.search(rf'{my_class}\s*(?:类|份额)[^。\n]*?暂停(?:(?<!大额)申购|办理)', text_norm) or \
                     re.search(rf'暂停\s*[^。\n]*?{my_class}\s*(?:类|份额)[^。\n]*?(?<!大额)申购', text_norm)
            if m_susp and '大额' not in m_susp.group(0) and '美元' not in m_susp.group(0):
                result['direct_daily_limit'] = 0
                result['direct_limit_status'] = '暂停申购'
                return result

        # === 优先匹配恢复申购 / 取消大额申购限制公告（严格排除“恢复申购+限制大额”及正文含具体数值限额的复合公告） ===
        has_title_restriction = (
            any(k in target_title for k in ['限制大额', '暂停大额', '限制申购', '调整大额', '金额限制'])
            or ('限额' in target_title and '取消' not in target_title)
        )
        has_body_restriction = bool(
            (FinancialEventFSM.ADJUST_REGEX.search(text_norm) or FinancialEventFSM.RESTRICT_REGEX.search(text_norm))
            and not FinancialEventFSM.CANCEL_LIMIT_REGEX.search(text_norm)
        )
        is_resumption = (('恢复' in target_title and '申购' in target_title) or
                         ('取消' in target_title and any(k in target_title for k in ['限额', '上限', '规模', '额度']))) and not has_title_restriction and not has_body_restriction
        if is_resumption:
            # 确认是否仅适用于代销渠道
            if '代销' in target_title and '直销' not in target_title:
                pass
            else:
                result['direct_daily_limit'] = None
                result['direct_limit_status'] = '开放申购'
                return result

        # === 多模式提取直销限额 ===
        # 模式0a: "由 X 元调整为 Y 元"（精准提取调整后的目标金额 Y，剔除被替代的原限额 X）
        m_adjust = re.search(
            r'(?:直销(?:机构|渠道|平台|柜台)?.*?)?由\D{0,15}?([0-9,]+(?:\.\d+)?)\s*元.*?(?:调整为|上调至|下调至|调整至)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*元',
            text_norm
        )
        if m_adjust:
            val = int(float(m_adjust.group(2).replace(',', '')))
            if val > 0:
                result['direct_daily_limit'] = val
                result['direct_limit_status'] = f'限{val}元/日'
                return result

        # 模式0: 基金代码精准匹配表格（如南方021000公告表格）
        m_code = re.search(rf'{code}\D{{0,60}}?(?:该基金份额的)?(?:限制金额|限额)\s*([0-9,]+(?:\.\d+)?)\s*元', text_norm) or \
                 re.search(rf'(?:限制金额|限额)\D{{0,60}}?{code}\D{{0,20}}?([0-9,]+(?:\.\d+)?)\s*元', text_norm)

        # 模式0b: 优先匹配本份额专属直销限额或公告
        m0 = None
        if my_class:
            m0 = re.search(
                rf'{my_class}\s*(?:类|份额)[^A-Z。\n]{{0,120}}?(?:不超过|不得超(?:过)?|上限为?|限额为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)',
                text_norm
            ) or re.search(
                r'(?:通过|经由?|在)?(?:本)?(?:公司|基金管理人)?直销(?:机构|渠道|平台|柜台)?'
                rf'.*?{my_class}[^A-Z。\n]{{0,80}}?'
                r'(?:不超过|不得超(?:过)?|限额为?|上限为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)',
                text_norm
            ) or re.search(
                rf'单个基金账户单日累计申购\s*{my_class}.*?金额(?:不得超(?:过)?|不超过)\s*([0-9,]+(?:\.\d+)?)\s*元',
                text_norm
            )

        # 模式0c: 若公告标题指明了本份额（如"I类基金份额申购...金额限制的公告"），提取该公告中的金额
        m_title_class = None
        if my_class and f'{my_class}类' in text_norm[:200]:
            m_title_class = re.search(r'(?:调整后)?限额\s*([0-9,]+(?:\.\d+)?)\s*元', text_norm) or \
                            re.search(r'限制金额\s*([0-9,]+(?:\.\d+)?)\s*元', text_norm)

        # 模式1: "通过本公司直销机构...不超过 X 元"
        m1 = re.search(
            r'(?:通过|经由?)(?:本)?(?:公司|基金管理人)?直销(?:机构|渠道|平台|柜台|中心)?'
            r'(?:(?!代销).)*?'
            r'(?:不超过|限额为?|上限为?|均应不超过|限制(?:仍)?为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)',
            text_norm
        )
        # 模式2: "在直销机构...金额上限为 X 元" / "超过 X 元...有权拒绝"（招商、华夏、万家等）
        m2 = re.search(
            r'直销(?:机构|渠道|平台|柜台|中心)?(?:(?!代销).)*?(?:金额上限为|上限为|限额为?|不超过|均应不超过|限制(?:仍)?为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)',
            text_norm
        ) or re.search(
            r'(?:在|调整)(?:本公司)?直销(?:机构|渠道|平台|中心)?'
            r'(?:(?!代销).)*?(?:超过|高于)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)',
            text_norm
        )
        # 模式3: "直销" 后紧跟表格数据中的限额数字（大成等）
        m3 = re.search(
            r'直销(?:机构|渠道|平台|柜台|中心)?(?:\s*(?:（[^）]*）)?)?\s*(?:申购|买入)'
            r'.*?(?:累计金额应?不超过|累计上限为?|单笔.*?上限为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)',
            text_norm
        )
        # 模式4: "直销" 段落中出现 "不超过 X 元"（宽松匹配，排除包含代销的跨句子干扰）
        m4 = re.search(r'直销(?:(?!代销).){0,300}?(?:不超过|上限|均应不超过|限制(?:仍)?为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)', text_norm)
        # 模式5: "直销电子交易平台" 专用（华夏等，允许更长距离匹配）
        m5 = re.search(r'直销电子交易平台.{0,500}?(?:不超过|上限为?)\s*(?:人民币)?\s*([0-9,]+(?:\.\d+)?)\s*(?:元|元人民币)', text_norm)

        # 按优先级取值
        match_candidates = ([m_code] if m_code else []) + ([m0] if m0 else []) + ([m_title_class] if m_title_class else []) + [m1, m2, m3, m5, m4]
        for match in match_candidates:
            if match:
                raw_val = match.group(1).replace(',', '')
                dl = int(float(raw_val))
                if dl > 0:
                    result['direct_daily_limit'] = dl
                    result['direct_limit_status'] = f'限{dl}元/日'
                    break

        # 检查直销渠道是否全面暂停（仅当未提取到限额时才判定，且严格排除“暂停大额申购”）
        if not result['direct_daily_limit']:
            if my_class and re.search(rf'{my_class}\s*类基金份额暂停(?<!大额)申购', text_norm) and '大额' not in target_title:
                result['direct_daily_limit'] = 0
                result['direct_limit_status'] = '暂停申购'
            elif (re.search(r'(?:在)?直销(?:机构|渠道|平台|中心)?.{0,10}?暂停(?<!大额)申购', text_norm) or \
                  re.search(r'直销.*?暂停(?<!大额)申购', text_norm)) and \
                 '大额' not in target_title and not re.search(r'直销.*?暂停大额', text_norm):
                result['direct_daily_limit'] = 0
                result['direct_limit_status'] = '暂停申购'

        return result
    except Exception as e:
        print(f'  [WARN] 抓取 {code} 直销限额公告失败: {e}')
        return {}


# 校验范围缓存（避免每次调用 validate 都读文件）
_VALIDATION_CACHE = None


def validate(data):
    """校验数据 - 范围从 config/algorithm.json 读取（首次读取后缓存）"""
    global _VALIDATION_CACHE
    if _VALIDATION_CACHE is None:
        config_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'algorithm.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            _VALIDATION_CACHE = {k: tuple(v) for k, v in json.load(f)['validation'].items()}
    checks = _VALIDATION_CACHE
    cleaned = {}
    for k, v in data.items():
        if k in checks:
            lo, hi = checks[k]
            if v is not None and lo <= v <= hi:
                cleaned[k] = v
            else:
                print(f'  [校验] {k}={v} 超范围，已丢弃')
        else:
            cleaned[k] = v
    return cleaned


def load_cached_funds():
    """加载已存在的 public/data/funds.json 缓存"""
    if os.path.exists(OUTPUT):
        try:
            with open(OUTPUT, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, list):
                return {item['code']: item for item in data if isinstance(item, dict) and 'code' in item}
        except Exception as e:
            print(f'  [WARN] 读取本地缓存失败: {e}')
    return {}


def fetch_market_announcement_feed(max_pages=3, page_size=100, timeout=10):
    """
    【CDC增量流】获取全市场最新公告 Feed 流
    从东财全市场公告接口拉取最近 N 页公告，用于快速检测标的池是否有新公告发布
    """
    ann_headers = {**HEADERS, 'Referer': 'https://fundf10.eastmoney.com/'}
    feed_items = []
    for page in range(1, max_pages + 1):
        url = f'http://api.fund.eastmoney.com/f10/JJGG?callback=jQuery&fundcode=&pageIndex={page}&pageSize={page_size}&type=0'
        try:
            resp = requests.get(url, headers=ann_headers, timeout=timeout)
            resp.encoding = 'utf-8'
            m = re.search(r'jQuery\((.*)\)', resp.text, re.DOTALL)
            if not m:
                break
            data = json.loads(m.group(1))
            items = data.get('Data', [])
            if not items:
                break
            feed_items.extend(items)
        except Exception as e:
            print(f'  [WARN] 获取全市场公告 Feed 第 {page} 页失败: {e}')
            break
    return feed_items


def detect_cdc_affected_funds(feed_items, universe_codes, fallback_data):
    """
    【CDC增量流】从全市场公告中精确定位属于标的池且与申购/限额/费率相关的标的代码
    支持母子基金兄弟代码联动（A/C/D/E/F/I份额拓扑关联）与产品系列主干名称匹配
    """
    LIMIT_KEYWORDS = [
        '大额申购', '暂停大额', '暂停申购', '限制大额', '调整大额', '限制申购',
        '申购业务上限', '金额限制', '限额申购',
        '恢复申购', '恢复大额', '恢复办理', '取消限额', '取消大额', '取消上限', '取消申购上限',
        '直销电子交易平台', '直销渠道', '直销柜台',
        '规模上限', '总规模',
        '费率优惠', '降低费率', '调整费率',
    ]

    affected_codes = set()
    universe_set = set(universe_codes)

    # 建立基金家族（同一基金公司+同一指数+相似简称）与兄弟代码联动拓扑
    family_map = {}
    for c1 in universe_codes:
        item1 = fallback_data.get(c1, {})
        bros = {c1}
        name1 = item1.get('name', '')
        base_name1 = re.sub(r'[\(（]?\s*(?:人民币)?(?<![A-Za-z])[A-Za-z]\s*(?:类|份额)?\s*[\)）]?$', '', name1).strip()
        base_name1 = re.sub(r'[\(（]QDII[\)）]', '', base_name1).replace('联接', '').strip()
        for c2 in universe_codes:
            if c1 == c2:
                continue
            item2 = fallback_data.get(c2, {})
            name2 = item2.get('name', '')
            base_name2 = re.sub(r'[\(（]?\s*(?:人民币)?(?<![A-Za-z])[A-Za-z]\s*(?:类|份额)?\s*[\)）]?$', '', name2).strip()
            base_name2 = re.sub(r'[\(（]QDII[\)）]', '', base_name2).replace('联接', '').strip()
            if item1.get('index_type') == item2.get('index_type') and item1.get('manager_company') == item2.get('manager_company'):
                if base_name1 in base_name2 or base_name2 in base_name1 or ('纳斯达克100' in name1 and '纳指100' in name2) or ('标普500' in name1 and '标普500' in name2):
                    bros.add(c2)
        family_map[c1] = bros

    def _infer_share_class(c):
        info = fallback_data.get(c, {})
        sc = (info.get('share_class') or '').upper()
        if sc:
            return sc
        nm = info.get('name', '')
        m_sc = re.search(r'(?<![A-Za-z])([A-Z])(?:类|份额|端)?$', nm)
        return m_sc.group(1) if m_sc else ''

    for item in feed_items:
        fc = item.get('FUNDCODE')
        title = item.get('TITLE', '')
        # 排除节假日临时休市、纯美元份额、纯总规模上限
        if _is_excluded_announcement_title(title):
            continue

        is_quota_event = is_quota_announcement_title(title)
        if not is_quota_event:
            continue

        title_classes = extract_title_share_classes(title)

        def _filter_bros_by_class(bros_set):
            if not title_classes:
                return set(bros_set)
            matched = set()
            for c in bros_set:
                sc = _infer_share_class(c)
                if sc:
                    if sc in title_classes:
                        matched.add(c)
                elif title_classes & {'A', 'C'}:
                    matched.add(c)
            return matched

        # 检查是否直接命中代码（及其兄弟关联代码）
        if fc in universe_set or fc in family_map:
            bros = _filter_bros_by_class(family_map.get(fc, {fc}))
            if bros:
                affected_codes.update(bros)
                print(f'  [CDC事件命中] 标的代码 {fc} (及同家族关联份额 {bros}) 发布限购相关公告: {title} ({item.get("PUBLISHDATEDesc")})')
            continue

        # 检查标题中是否包含代码
        for code in universe_set:
            if code in title:
                bros = _filter_bros_by_class(family_map.get(code, {code}))
                if bros:
                    affected_codes.update(bros)
                    print(f'  [CDC事件命中] 公告标题提及标的代码 {code} (及同家族关联份额 {bros}): {title}')

        # 检查标题中是否包含基金系列核心简称
        for code, bros in family_map.items():
            f_name = fallback_data.get(code, {}).get('name', '')
            core_name = re.sub(r'[\(（]?\s*(?:人民币)?(?<![A-Za-z])[A-Za-z]\s*(?:类|份额)?\s*[\)）]?$', '', f_name).strip()
            core_name = re.sub(r'[\(（]QDII[\)）]', '', core_name).strip()
            if len(core_name) >= 5 and core_name in title:
                filtered_bros = _filter_bros_by_class(bros)
                if filtered_bros and not filtered_bros.issubset(affected_codes):
                    affected_codes.update(filtered_bros)
                    print(f'  [CDC事件命中] 公告标题提及基金系列 {core_name} (关联份额 {filtered_bros}): {title}')

    return affected_codes


def scrape_single_fund_record(code, index_type, fallback_item, cached_item=None, full_refresh=True):
    """
    抓取单只基金的数据。
    若 full_refresh 为 True，拉取主页、F10、费率、公告原件全文；
    若 full_refresh 为 False，拉取主页行情并复用缓存中已核验的 F10 档案、费率和直销政策。
    """
    base = dict(fallback_item or {})
    base['code'] = code
    base['index_type'] = index_type

    page_data = scrape_fund_page(code)
    # 保留天天基金实盘原始限额快照，防止增量兜底回填缓存值后误触发“实盘正向恢复”覆盖直销停购
    raw_page_live_lim = page_data.get('daily_limit')
    raw_page_live_st = page_data.get('limit_status')
    if page_data.get('limit_status'):
        _LAST_PAGE_STATUS[code] = page_data.get('limit_status')

    if full_refresh or not cached_item:
        f10_data = scrape_f10_page(code)
        fee_data = scrape_fee_page(code)
        limit_data = scrape_limit_announcement(code)
    else:
        # 增量模式：复用已核验的静态信息与直销公告结论
        static_keys = ['full_name', 'fund_type', 'manager_company', 'custodian', 'manager_person', 'inception_date']
        fee_keys = ['mgmt_fee', 'custody_fee', 'sales_fee', 'purchase_fee']
        ann_keys = [
            'direct_daily_limit', 'direct_limit_status', 'is_direct_explicit',
            'agency_daily_limit', 'agency_limit_status', 'is_agency_explicit',
            'quota_sharing', 'quota_shared_desc', 'limit_announcement_id',
            'effective_date', 'announcement_pub_date', 'announcement_url', 'announcement_title'
        ]

        f10_data = {k: cached_item[k] for k in static_keys if k in cached_item}
        fee_data = {k: cached_item[k] for k in fee_keys if k in cached_item}
        limit_data = {k: cached_item[k] for k in ann_keys if k in cached_item}

        # 如果主页解析出的代销限购状态与缓存档案不一致，必须回查最新法定公告以防节假日/盘后临时暂停误判
        cached_agency_st = cached_item.get('limit_status')
        cached_agency_lim = cached_item.get('daily_limit')
        page_st = page_data.get('limit_status')
        page_lim = page_data.get('daily_limit')

        if page_st and (page_st != cached_agency_st or page_lim != cached_agency_lim):
            fresh_ann = scrape_limit_announcement(code)
            if fresh_ann:
                limit_data.update(fresh_ann)
            # 若无新公告且页面仅显示临时"暂停申购"（常见于美股休市日或盘后维护），保留已核验法定限额
            if (page_st == '暂停申购' and cached_agency_st and cached_agency_st != '暂停申购'
                    and (not fresh_ann or fresh_ann.get('limit_announcement_id') == cached_item.get('limit_announcement_id'))):
                page_data['limit_status'] = cached_agency_st
                page_data['daily_limit'] = cached_agency_lim
                limit_data['agency_limit_status'] = cached_agency_st
                limit_data['agency_daily_limit'] = cached_agency_lim
        else:
            if cached_agency_st is not None:
                limit_data.setdefault('agency_limit_status', cached_agency_st)
                limit_data.setdefault('agency_daily_limit', cached_agency_lim)

    # 先合并除限额公告外的所有数据
    merged = {**base, **page_data, **f10_data, **fee_data}

    # =========================================================================
    # 通用渠道准入继承与法定公告第一信源权威裁决引擎 (彻底消除任何硬编码代码分支)
    # =========================================================================

    # 实盘正向额度恢复检测：当天天基金实盘页面明确开放了正向数值限额（如 限5元/日），
    # 而 F10 公告列表仍停留在 1 天以上的旧“暂停申购”公告时，优先采信实盘正向额度，避免陈旧停购公告覆盖新开放额度
    page_live_lim = raw_page_live_lim
    page_live_st = raw_page_live_st
    has_live_positive_quota = (
        isinstance(page_live_lim, (int, float))
        and page_live_lim > 0
        and isinstance(page_live_st, str)
        and '限' in page_live_st
    )
    ann_is_stale_suspend = (
        _is_announcement_older_than_days(limit_data, days=1)
        and (
            limit_data.get('agency_limit_status') == '暂停申购'
            or limit_data.get('direct_limit_status') == '暂停申购'
        )
    )
    if has_live_positive_quota and ann_is_stale_suspend:
        if limit_data.get('agency_limit_status') == '暂停申购':
            limit_data['agency_daily_limit'] = page_live_lim
            limit_data['agency_limit_status'] = page_live_st
        if limit_data.get('direct_limit_status') == '暂停申购' and base.get('direct_limit_status') != '未开通直销':
            limit_data['direct_daily_limit'] = page_live_lim
            limit_data['direct_limit_status'] = page_live_st

    # 1. 直销渠道裁决 (Direct Sales Invariant):
    direct_limit = limit_data.get('direct_daily_limit')
    direct_status = limit_data.get('direct_limit_status')
    is_direct_explicit = limit_data.get('is_direct_explicit', False)

    # 准入保护律：若产品设立文件或基准档案载明“未开通直销”，在未发生显式针对本代码/份额的开通公告前，严格保持未开通
    if base.get('direct_limit_status') == '未开通直销' and not is_direct_explicit:
        limit_data['direct_daily_limit'] = 0
        limit_data['direct_limit_status'] = '未开通直销'
    elif direct_status is not None:
        # 权威采纳：最新法定公告显式解析出的直销限额与状态
        limit_data['direct_daily_limit'] = direct_limit
        limit_data['direct_limit_status'] = direct_status
    else:
        # 未提取到直销专属公告时，直销渠道跟随代销或保持基准
        agency_status = merged.get('limit_status')
        agency_limit = merged.get('daily_limit')
        if agency_status == '暂停申购':
            limit_data['direct_daily_limit'] = 0
            limit_data['direct_limit_status'] = '暂停申购'
        elif agency_limit is not None and agency_limit > 0:
            limit_data['direct_daily_limit'] = agency_limit
            limit_data['direct_limit_status'] = f'限{agency_limit}元/日'
        else:
            limit_data['direct_daily_limit'] = base.get('direct_daily_limit')
            limit_data['direct_limit_status'] = base.get('direct_limit_status')

    # 2. 代销渠道裁决 (Agency Sales Invariant):
    agency_ann_status = limit_data.get('agency_limit_status')
    agency_ann_limit = limit_data.get('agency_daily_limit')
    is_agency_explicit = limit_data.get('is_agency_explicit', False)

    # 准入保护律：若产品设立文件或基准档案载明“未开通代销”，在未发生显式针对本代码/份额的开通公告前，严格保持未开通
    if base.get('limit_status') == '未开通代销' and not is_agency_explicit:
        merged['limit_status'] = '未开通代销'
        merged['daily_limit'] = 0
    elif agency_ann_status is not None:
        # 公告看板原则：只做最新法定公告限购情况展示，以基金公司法定公告为最高第一信源，
        # 不做15点收盘前销售平台页面是否延迟切换的验证。只要最新公告明确了政策（无论是全基金停购还是渠道专属限额），
        # 直接采纳公告最新状态，确保全天各抓取节点展示一致
        merged['limit_status'] = agency_ann_status
        merged['daily_limit'] = agency_ann_limit
    elif base.get('limit_status') == '暂停申购' and not is_agency_explicit:
        # 当基准档案中代销渠道为已核验的“暂停申购”（如多代销渠道受限），在无显式官方代销开通/恢复公告前，严格保持暂停申购
        merged['limit_status'] = '暂停申购'
        merged['daily_limit'] = 0

    # 3. 份额共享属性裁决 (Quota Sharing):
    if limit_data.get('quota_sharing'):
        merged['quota_sharing'] = limit_data['quota_sharing']
        if limit_data.get('quota_shared_desc'):
            merged['quota_shared_desc'] = limit_data['quota_shared_desc']
    elif not merged.get('quota_sharing'):
        merged['quota_sharing'] = base.get('quota_sharing', 'SHARED')
        merged['quota_shared_desc'] = base.get('quota_shared_desc', '')

    # 合并直销结果与公告元数据
    merged['direct_daily_limit'] = limit_data.get('direct_daily_limit')
    merged['direct_limit_status'] = limit_data.get('direct_limit_status')
    if limit_data.get('limit_announcement_id'):
        merged['limit_announcement_id'] = limit_data['limit_announcement_id']
    if limit_data.get('effective_date'):
        merged['effective_date'] = limit_data['effective_date']
    if limit_data.get('announcement_pub_date'):
        merged['announcement_pub_date'] = limit_data['announcement_pub_date']
    if limit_data.get('announcement_url'):
        merged['announcement_url'] = limit_data['announcement_url']
    if limit_data.get('announcement_title'):
        merged['announcement_title'] = limit_data['announcement_title']

    merged = validate(merged)

    # 确保有 name 字段
    if 'name' not in merged:
        merged['name'] = base.get('name', f'基金{code}')

    total_fields = len(page_data) + len(f10_data) + len(fee_data) + len(limit_data)
    return merged, total_fields


def main():
    parser = argparse.ArgumentParser(description="基金数据抓取与量化工程引擎 (含 CDC 增量变更流与并发通算)")
    parser.add_argument('codes', nargs='*', default=None, help="指定抓取的基金代码列表（如留空则处理标的池全量基金）")
    parser.add_argument('--full', action='store_true', help="强制全量抓取所有基金的全部4项数据（主页、F10、费率、公告）")
    parser.add_argument('--incremental', '--cdc', action='store_true', help="启用 CDC 增量变更流模式（推荐，秒级更新）")
    parser.add_argument('--workers', type=int, default=5, help="并发网络线程数（默认 5）")
    args = parser.parse_args()

    print('=' * 60)
    print('基金数据抓取与量化工程引擎启动')
    print('=' * 60)

    fallback = load_fallback()
    cached = load_cached_funds()

    # 确定目标标的列表与运行模式
    if args.codes:
        target_list = [(c, fallback.get(c, {}).get('index_type', '')) for c in args.codes]
        force_full = True
        is_cdc = False
        print(f"模式: 指定标的抓取 ({len(target_list)} 只标的)")
    elif args.full:
        target_list = FUND_LIST
        force_full = True
        is_cdc = False
        print(f"模式: 全量深度抓取 ({len(target_list)} 只标的，全维度并发拉取)")
    else:
        target_list = FUND_LIST
        force_full = False
        is_cdc = True
        print(f"模式: CDC 增量变更流模式 (全市场事件驱动，秒级更新)")

    affected_codes = set()
    if is_cdc:
        print("[CDC 增量流] 正在拉取全市场最新公告 Feed 流...")
        feed_items = fetch_market_announcement_feed(max_pages=5, page_size=100)
        universe_codes = [c for c, _ in FUND_LIST]
        affected_codes = detect_cdc_affected_funds(feed_items, universe_codes, fallback)

        # 标的池全量代码并发公告巡检兜底（覆盖仅挂在 D/E/F/I 等特定份额代码下、未同步挂在 A 类下的专属公告）
        print("[CDC 增量流] 执行标的池全量公告巡检校验...")
        ann_headers = {**HEADERS, 'Referer': 'https://fundf10.eastmoney.com/'}

        def _probe_code_notice(u_code):
            if u_code in affected_codes:
                return []
            my_sc = (fallback.get(u_code, {}).get('share_class') or '').upper()
            try:
                u_url = f'http://api.fund.eastmoney.com/f10/JJGG?callback=jQuery&fundcode={u_code}&pageIndex=1&pageSize=5&type=0'
                u_res = requests.get(u_url, headers=ann_headers, timeout=5)
                m_u = re.search(r'jQuery\((.*)\)', u_res.text, re.DOTALL)
                if not m_u:
                    return []
                u_data = json.loads(m_u.group(1))
                for itm in u_data.get('Data', []):
                    t = itm.get('TITLE', '')
                    aid = itm.get('ID')
                    if _is_excluded_announcement_title(t):
                        continue
                    if not is_quota_announcement_title(t):
                        continue
                    # 严格隔离其他份额（如 T类/I类）专属公告
                    t_classes = extract_title_share_classes(t)
                    if t_classes:
                        if my_sc:
                            if my_sc not in t_classes:
                                continue
                        elif not (t_classes & {'A', 'C'}):
                            continue
                    if aid and aid != cached.get(u_code, {}).get('limit_announcement_id'):
                        return [(u_code, t, aid)]
                    break
            except Exception:
                pass
            return []

        probe_codes = [c for c in universe_codes if c not in affected_codes]
        if probe_codes:
            with ThreadPoolExecutor(max_workers=8) as probe_ex:
                for hits in probe_ex.map(_probe_code_notice, probe_codes):
                    for u_code, t, aid in hits:
                        print(f'  [标的池主动巡检发现新公告] [{u_code}]: {t} (ID: {aid})')
                        affected_codes.add(u_code)

        if affected_codes:
            print(f"[CDC 增量流] 发现 {len(affected_codes)} 只基金有最新限额/费率公告，将对这部分标的执行深度重解析: {sorted(list(affected_codes))}")
        else:
            print(f"[CDC 增量流] 全市场 Feed 未检测到标的池限购公告变更，全量 {len(FUND_LIST)} 只标的将通过并发增量流刷新行情，并复用已审计档案")

    # 并发执行抓取任务
    results_map = {}
    updated = 0
    errors = []

    def run_fund_task(item):
        code, index_type = item
        fb_item = fallback.get(code, {})
        cached_item = cached.get(code)
        # 判断是否需要全量深度抓取
        full_req = force_full or (code in affected_codes) or (cached_item is None)
        try:
            fund_dict, total_fields = scrape_single_fund_record(
                code, index_type, fb_item, cached_item, full_refresh=full_req
            )
            return code, fund_dict, total_fields, full_req, None
        except Exception as e:
            return code, None, 0, full_req, str(e)

    workers = max(1, min(args.workers, len(target_list)))
    print(f"\n启动并发工作线程池 (Workers={workers})...")
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(run_fund_task, item): item[0] for item in target_list}
        for future in as_completed(futures):
            code = futures[future]
            try:
                c, f_dict, total_fields, full_req, err = future.result()
                if err:
                    errors.append(f'{code}: 抓取失败: {err}')
                    # 失败回退到本地缓存或兜底
                    fb_item = fallback.get(code, {})
                    results_map[code] = cached.get(code) or fb_item
                    print(f'  [WARN] [{code}] 抓取异常，使用兜底/缓存: {err}')
                else:
                    results_map[code] = f_dict
                    if total_fields > 0:
                        updated += 1
                    status_lbl = "深度抓取" if full_req else "增量行情"
                    print(f'  [OK] [{code}] {f_dict.get("name", "")} ({status_lbl}, {total_fields} 字段)')
            except Exception as ex:
                errors.append(f'{code}: 线程未捕获异常: {ex}')
                results_map[code] = cached.get(code) or fallback.get(code, {})

    # 按照 FUND_LIST 原始顺序整理结果，若只抓取特定代码则与现有 public/data/funds.json 合并
    if args.codes:
        final_results = []
        for code, idx_type in FUND_LIST:
            if code in results_map:
                final_results.append(results_map[code])
            elif code in cached:
                final_results.append(cached[code])
            else:
                final_results.append(fallback.get(code, {}))
    else:
        final_results = [results_map[code] for code, _ in FUND_LIST if code in results_map]

    # 同家族实盘正向恢复联动：若某基金主份额（如 A/C）已实盘恢复正向额度而 F10 停购公告已过期(>1天)，
    # 同步更新同家族依赖该同一旧停购公告的兄弟份额（如未开通天天代销的 F 类）直销渠道额度，并保持代销渠道真实状态
    by_code = {r['code']: r for r in final_results if isinstance(r, dict) and 'code' in r}
    for r in final_results:
        if r.get('direct_limit_status') == '暂停申购' and _is_announcement_older_than_days(r, days=1):
            r_aid = r.get('limit_announcement_id')
            r_fb = fallback.get(r['code'], {})
            if r_fb.get('direct_limit_status') == '未开通直销':
                continue
            for sib_code in (r.get('siblings') or r_fb.get('siblings') or []):
                if sib_code == r['code'] or sib_code not in by_code:
                    continue
                sib = by_code[sib_code]
                if (
                    r_aid and sib.get('limit_announcement_id') == r_aid
                    and isinstance(sib.get('direct_daily_limit'), (int, float))
                    and sib.get('direct_daily_limit') > 0
                ):
                    r['direct_daily_limit'] = sib['direct_daily_limit']
                    r['direct_limit_status'] = sib['direct_limit_status']
                    if _LAST_PAGE_STATUS.get(r['code']) == '未开通代销':
                        r['limit_status'] = '未开通代销'
                        r['daily_limit'] = 0
                    break

    # 输出时间戳（强制使用北京时间 UTC+8）
    from datetime import datetime, timezone, timedelta
    tz_beijing = timezone(timedelta(hours=8))
    timestamp = datetime.now(tz_beijing).strftime('%Y-%m-%dT%H:%M:%S')
    for r in final_results:
        r['updated_at'] = timestamp

    # 增润量化多因子指标 (TD / IR)
    try:
        from simulate import enrich_funds_with_quant_factors
        final_results, _ = enrich_funds_with_quant_factors(final_results)
    except Exception as ex:
        print(f'  [WARN] 增润量化多因子指标异常: {ex}')

    # 追踪与记录申购限购变更 (Quota Intelligence Tracker)
    try:
        from limit_tracker import update_limit_changes_file
        changes_res, new_ch = update_limit_changes_file(final_results, old_funds_path=OUTPUT)
        if new_ch:
            print(f'  [限购监控] 检测到 {len(new_ch)} 只基金限购/额度状态发生变更并已记录')
            for ch in new_ch:
                print(f'    - [{ch["code"]}] {ch["name"]}: {ch["change_type_label"]} ({ch["summary"]})')
        else:
            print(f'  [限购监控] 今日限购巡检完毕，无新增额度调整 (共监控 {len(final_results)} 只标的)')
    except Exception as ex:
        print(f'  [WARN] 追踪限购变动异常: {ex}')

    # 写入 JSON
    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, 'w', encoding='utf-8') as f:
        json.dump(final_results, f, ensure_ascii=False, indent=2)

    # 自动同步写入 fallback 基准兜底文件，确保 CI 与测试环境双表自洽一致
    try:
        os.makedirs(os.path.dirname(FALLBACK), exist_ok=True)
        with open(FALLBACK, 'w', encoding='utf-8') as f:
            json.dump(final_results, f, ensure_ascii=False, indent=2)
    except Exception as ex:
        print(f'  [WARN] 同步 fallback 失败: {ex}')

    print(f'\n{"=" * 60}')
    print(f'抓取完成: {updated}/{len(target_list)} 只基金更新 (总计 {len(final_results)} 只标的)')
    print(f'输出: {OUTPUT}')
    if errors:
        print(f'警告: {len(errors)} 个问题')
        for e in errors:
            print(f'  - {e}')
    print('=' * 60)

    # 输出结构化摘要供 CI/CD 解析
    summary = {
        'timestamp': timestamp,
        'total': len(target_list),
        'updated': updated,
        'failed': len(errors),
        'errors': errors,
    }
    print(f'\n__SCRAPE_SUMMARY__{json.dumps(summary, ensure_ascii=False)}__SCRAPE_SUMMARY__')

    return 0 if updated > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
