"""质控报告生成：独立 HTML（可直接打印/归档）。"""
import html, json, os, datetime
from . import config

GRADE_COLOR = {'甲级': '#12805c', '乙级': '#b7791f', '丙级': '#c53030'}


def _e(v):
    return html.escape(str(v if v is not None else ''))


def _ranges(seg):
    return '、'.join(f"{d['name']}（{d['page_ranges']}页）" for d in seg['docs'])


def _sig_img(name, case_id):
    """签名区域截图内嵌为 base64，保证单文件报告可直接归档查看。"""
    if not name:
        return ''
    p = os.path.join(config.CASES_DIR, case_id, 'signatures', os.path.basename(name))
    if not os.path.isfile(p):
        return ''
    try:
        import base64
        b64 = base64.b64encode(open(p, 'rb').read()).decode()
        return f"<img class='sigimg' src='data:image/png;base64,{b64}' alt='签名区域截图'>"
    except Exception:
        return ''


def _quality_note(result):
    if result.get('semantic_error'):
        return '内涵质控未完整完成，分数及等级仅供参考，不能视为全部检查通过。' + result['semantic_error']
    if any(s.get('status') == 'skipped' for s in result.get('semantic_stats') or []):
        return '本次未执行内涵质控，分数及等级仅基于已执行的检查，不代表完整质控结论。'
    return ''


def build(case, run, result, findings, facts, seg, stages, out_path):
    summary = result.get('counts', {})
    score = result.get('score')
    grade = result.get('grade', '')
    color = GRADE_COLOR.get(grade, '#334155')
    patient = facts.get('patient', {})
    diag = facts.get('diagnoses', {})
    quality_note = _quality_note(result)
    quality_html = f"<p class='tag warn'>{_e(quality_note)}</p>" if quality_note else ''

    section_rows = ''.join(
        f"<tr><td>{_e(s['name'])}</td><td>{s['max']}</td><td>{s['deduction']}</td>"
        f"<td>{s['score']}</td><td><div class='bar'><i style='width:{max(0, s['score']/s['max']*100):.0f}%'></i></div></td></tr>"
        for s in result.get('sections', []))

    finding_rows = []
    for i, f in enumerate(findings, 1):
        clause = ''
        if f.get('veto'):
            clause = "<span class='tag danger'>单项否决</span>"
        elif f.get('grade_clause'):
            clause = f"<span class='tag danger'>{_e(f['grade_clause'])}级条款</span>"
        if float(f.get('confidence') or 1) <= 0.5:
            clause += "<span class='tag warn'>需人工核对</span>"
        origin = {'rule': '规则引擎', 'llm': '内涵质控', 'insurance': '医保规则'}.get(
            f.get('origin'), '内涵质控')
        cmp_html = ''.join(
            f"<div class='muted'>对照：{_e(c.get('label'))}（第{_e(c.get('page'))}页）{_e((c.get('quote') or '')[:90])}"
            f"{_sig_img(c.get('image_file'), case.get('id'))}</div>"
            for c in (f.get('comparisons') or []))
        finding_rows.append(f"""
        <tr>
          <td>{i}</td>
          <td><b>{_e(f.get('title'))}</b><div class='muted'>{_e(f.get('rule_id'))} · {_e(f.get('dimension'))} · {origin}</div></td>
          <td>{_e({'严重':'高','一般':'中','轻微':'低'}.get(f.get('severity'), f.get('severity')))}<div class='muted'>扣{_e(f.get('deduction'))}分</div></td>
          <td>{clause}<div class='muted'>{_e(f.get('confidence'))}</div></td>
          <td>第{_e(f.get('page') if f.get('page') is not None else '-')}页<div class='muted'>{_e(f.get('doc'))}</div></td>
          <td class='quote'>{_e((f.get('evidence') or '')[:220])}{cmp_html}</td>
          <td>{_e(f.get('suggestion'))}</td>
          <td>{_e({'pending':'待复核','confirmed':'已确认','rejected':'误报'}.get(f.get('review_status'), '待复核'))}</td>
        </tr>""")

    diag_rows = ''.join(
        f"<tr><td>{'是' if d.get('primary') else ''}</td><td>{_e(d['name'])}</td>"
        f"<td>{_e(d.get('code') or '未匹配')}</td></tr>" for d in diag.get('list', []))

    stage_rows = ''.join(
        f"<tr><td>{_e(s['name'])}</td><td>{_e(s.get('status'))}</td><td>{_e(s.get('seconds') if s.get('seconds') is not None else '-')}</td>"
        f"<td>{_e(s.get('message'))}</td></tr>" for s in stages)

    eval_rows = ''.join(
        f"<tr><td>{_e(x['name'])}</td><td><span class='tag {'danger' if x['risk']=='高风险' else ('warn' if x['risk']=='中风险' else ('ok' if x['risk']=='通过' else 'low'))}'>{_e(x['risk'])}</span></td>"
        f"<td>{x['count']} 项</td><td>{x['deduction']} 分</td></tr>"
        for x in result.get('evaluations', []))

    ins = result.get('insurance') or {}
    ins_cat = ins.get('catalog') or {}
    ins_stats = ins.get('stats') or {}
    ins_rows = ''.join(
        f"<tr><td>{_e(x.get('name'))}</td><td>{_e(x.get('form') or '—')}</td>"
        f"<td>{_e((x.get('class') or '—') + '类')}</td>"
        f"<td>{_e(x.get('atcn') or '—')}</td><td>{_e(x.get('note') or '无')}</td>"
        f"<td>第{_e(x.get('page'))}页</td></tr>"
        for x in (ins.get('matched') or []))
    if ins_rows:
        ins_html = (f"<h2>五、医保用药合规核查</h2>"
                    f"<div class='muted'>目录：{_e(ins_cat.get('source_name'))}"
                    f"（{_e(ins_cat.get('version'))}，{_e(ins_cat.get('effective'))}起执行）　"
                    f"识别医嘱 {_e(ins_stats.get('order_pages'))} 页，匹配目录药品 "
                    f"{_e(ins_stats.get('matched'))} 种，其中有限定支付范围 "
                    f"{_e(ins_stats.get('limited'))} 种。医保用药提示不计入病历质量分。</div>"
                    f"<table><tr><th style='width:150px'>药品</th><th style='width:90px'>剂型</th>"
                    f"<th style='width:60px'>医保类别</th><th style='width:140px'>药理类别</th>"
                    f"<th>目录限定支付范围（备注）</th><th style='width:60px'>页码</th></tr>"
                    f"{ins_rows}</table>"
                    f"<div class='muted'>{_e(ins.get('note'))}</div>")
    else:
        ins_html = ("<h2>五、医保用药合规核查</h2><div class='muted'>"
                    f"{_e(ins.get('note') or '未匹配到医保目录药品。')}</div>")

    deident = result.get('deident') or {}
    veto_note = ''
    if (result.get('veto') or {}).get('count'):
        veto_note = (f"<div class='muted'>单项否决指标 {result['veto']['count']} 项，按院表合并扣 "
                     f"{result['veto']['deduction']} 分（不累积，未计入上表分项扣分），存在单项否决不得评为甲级。</div>")

    sig = result.get('signature_checks') or {}
    page_doc = {}
    for d in (seg or {}).get('docs', []) or []:
        for p in d.get('pages') or []:
            page_doc.setdefault(p, d.get('name'))
    if sig.get('available') and sig.get('checks'):
        sig_rows = ''.join(
            f"<tr><td>第{c.get('page')}页</td><td>{_e(page_doc.get(c.get('page'), '—'))}</td>"
            f"<td>{_e(c.get('label'))}</td>"
            f"<td><span class='tag {'ok' if c.get('status') == 'ink' else ('danger' if c.get('status') == 'blank' else 'warn')}'>"
            f"{_e(c.get('status_text'))}</span></td>"
            f"<td>{_e(c.get('verdict'))}<div class='muted'>"
            f"{'OCR 识别文字' if c.get('method') == 'ocr_text' else '墨迹占比 %.1f%% · 有效笔画 %s 段' % ((c.get('ink_ratio') or 0) * 100, c.get('components') or 0)}"
            f"</div></td>"
            f"<td>{_sig_img(c.get('image'), case.get('id'))}</td></tr>"
            for c in sig['checks'])
        sig_html = (f"<h2>九、签名区域图像核验</h2>"
                    f"<div class='muted'>原文件：{_e(sig.get('source'))}　渲染 {_e(sig.get('dpi'))}dpi　"
                    f"核验 {_e(sig.get('pages_checked'))} 页　检出笔迹 {(sig.get('summary') or {}).get('ink', 0)}、"
                    f"未检出 {(sig.get('summary') or {}).get('blank', 0)}、不确定 {(sig.get('summary') or {}).get('uncertain', 0)}。"
                    f"{_e(sig.get('disclaimer'))}</div>"
                    f"<table><tr><th style='width:64px'>页码</th><th style='width:110px'>所属文书</th>"
                    f"<th style='width:170px'>签名栏</th>"
                    f"<th style='width:86px'>核验结果</th><th>判定说明</th><th style='width:200px'>区域截图</th></tr>"
                    f"{sig_rows}</table>")
    else:
        sig_html = ("<h2>九、签名区域图像核验</h2><div class='muted'>"
                    f"{_e(sig.get('reason') or '未执行签名图像核验，请人工核对原件签名栏。')}</div>")

    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>病历质控报告 {_e(patient.get('name'))}</title>
<style>
:root{{--ink:#14213d;--muted:#64748b;--line:#e2e8f0;--brand:#0f5c8c}}
*{{box-sizing:border-box}} body{{margin:0;background:#f4f7fa;color:var(--ink);
font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;font-size:13px;line-height:1.7}}
.page{{max-width:1080px;margin:24px auto;background:#fff;padding:42px 48px;box-shadow:0 2px 16px rgba(15,45,75,.08)}}
.head{{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:3px solid var(--brand);padding-bottom:18px}}
h1{{font-size:24px;margin:0 0 6px}} h2{{font-size:16px;margin:30px 0 12px;padding-left:10px;border-left:4px solid var(--brand)}}
.muted{{color:var(--muted);font-size:11px}} table{{border-collapse:collapse;width:100%;margin:6px 0 4px}}
th,td{{border:1px solid var(--line);padding:8px 9px;text-align:left;vertical-align:top}}
th{{background:#f1f5f9;font-weight:600;font-size:12px}} .quote{{color:#334155;font-size:12px;max-width:260px}}
.score{{display:flex;gap:26px;align-items:center;margin:18px 0 8px;padding:20px 24px;background:#f8fafc;border:1px solid var(--line)}}
.score .num{{font-size:46px;font-weight:700;color:{color};line-height:1}} .score .grade{{font-size:22px;font-weight:700;color:{color}}}
.bar{{height:8px;background:#e6edf3;border-radius:4px;min-width:90px;overflow:hidden}} .bar i{{display:block;height:100%;background:var(--brand)}}
.tag{{display:inline-block;padding:1px 7px;border-radius:3px;font-size:11px}} .tag.danger{{background:#fdecec;color:#c53030}}
.tag.warn{{background:#fdf3e2;color:#b7791f}} .tag.ok{{background:#e7f6ef;color:#13795b}} .tag.low{{background:#eef2f6;color:#52677c}}
.sigimg{{display:block;width:190px;max-height:90px;object-fit:contain;border:1px solid var(--line);border-radius:4px;background:#fbfdff;margin-top:4px}}
ul{{margin:6px 0 0 18px;padding:0}} li{{margin:2px 0}} .foot{{margin-top:30px;padding-top:14px;border-top:1px solid var(--line);color:var(--muted);font-size:11px}}
@media print{{body{{background:#fff}} .page{{box-shadow:none;margin:0;padding:20px 26px;max-width:none}}}}
</style></head><body><div class="page">
<div class="head">
  <div><h1>病历质量智能质控报告</h1>
    <div class="muted">报告编号：{_e(run.get('id'))}　生成时间：{now}　质控模式：{_e({'standard':'标准','fast':'快速'}.get(run.get('mode'), run.get('mode')))}</div></div>
  <div style="text-align:right"><div class="muted">系统</div><b>医案智控 MRQC</b></div>
</div>

<h2>一、病例摘要</h2>
<table>
<tr><th style="width:90px">患者</th><td>{_e(patient.get('name'))}　{_e(patient.get('sex'))}　{_e(patient.get('age_homepage'))}岁</td>
    <th style="width:90px">住院号</th><td>{_e(patient.get('record_no'))}</td></tr>
<tr><th>科室</th><td>{_e(patient.get('dept'))}</td><th>页数</th><td>{_e(case.get('page_count'))} 页</td></tr>
<tr><th>入院时间</th><td>{_e(result.get('admission_time'))}</td><th>出院时间</th><td>{_e(result.get('discharge_time'))}</td></tr>
<tr><th>主要诊断</th><td colspan="3">{_e(diag.get('primary'))}</td></tr>
</table>

<h2>二、质控结论</h2>
{quality_html}
<div class="score">
  <div><div class="num">{score}</div><div class="muted">总分（满分100）</div></div>
  <div><div class="grade">{_e(grade)}</div><div class="muted">病历质量等级</div></div>
  <div style="flex:1"><b>风险等级：{_e(result.get('risk'))}</b>
    <div class="muted">{_e(result.get('grade_reason'))}</div>
    <div class="muted">共 {summary.get('total', 0)} 项缺陷，严重 {summary.get('severe', 0)} 项，单项否决 {(result.get('veto') or {}).get('count', 0)} 项，乙级条款 {summary.get('grade_yi', 0)} 项，丙级条款 {summary.get('grade_bing', 0)} 项。已脱敏 {deident.get('total', 0)} 处身份标识。</div>
  </div>
</div>

<h2>三、分项评价</h2>
<table><tr><th style="width:160px">评价维度</th><th>风险等级</th><th>问题数</th><th>扣分</th></tr>{eval_rows}</table>

<h2>四、评分项目得分</h2>
<table><tr><th>评分项目</th><th>标准分</th><th>扣分</th><th>得分</th><th>得分率</th></tr>{section_rows}</table>
{veto_note}

{ins_html}

<h2>六、缺陷明细</h2>
<table><tr><th style="width:34px">#</th><th style="width:180px">缺陷</th><th style="width:78px">程度</th><th style="width:74px">条款/置信</th>
<th style="width:86px">定位</th><th>原文依据</th><th style="width:180px">修改建议</th><th style="width:64px">复核</th></tr>
{''.join(finding_rows) or '<tr><td colspan="8">未发现缺陷</td></tr>'}</table>

<h2>七、结构化要素</h2>
<table><tr><th style="width:50px">主诊断</th><th>出院诊断</th><th style="width:150px">匹配编码</th></tr>{diag_rows}</table>

<h2>八、文书目录</h2>
<div>{_ranges(seg)}</div>

{sig_html}

<h2>十、质控流程</h2>
<table><tr><th style="width:140px">阶段</th><th style="width:90px">状态</th><th style="width:80px">耗时(秒)</th><th>说明</th></tr>{stage_rows}</table>

<h2>十一、方法与局限</h2>
<ul>
<li>形式质控：依据《院内病历质量检查评分规则（2021版配置）》《病历书写基本规范》《住院病案首页数据填写质量规范（暂行）》《病案管理质量控制指标（2021年版）》等规则化判定。</li>
<li>内涵质控：结合病历检索、ICD-10、药品知识、时限计算工具进行证据核验；每条缺陷均给出页码与原文依据。</li>
<li>评分定级：按院表 100 分制，甲级≥90 分、乙级 80–89.9 分、丙级<80 分；单项否决指标合并扣 10 分且不累积，存在单项否决不得评为甲级。</li>
<li>签名核验：对含签名栏的页面按需渲染原图，OCR 定位签名栏后对空白区域做墨迹检测，输出“检出笔迹/未检出/不确定”，仅作人工复核证据，不自动扣分；手写体与扫描质量存在局限，最终以原件为准。</li>
<li>医保用药：依据《国家基本医疗保险、生育保险和工伤保险药品目录（2025年）》备注栏限定支付范围与《医疗保障基金智能审核和监控规则库框架体系（1.0版）》，核查限适应症、限儿童、限二线、限工伤/生育保险、重复用药等；结果仅为医保支付合规提示，不计入病历质量分，需医保办/临床复核。</li>
<li>本报告为机器辅助质控结果，不替代临床专家终审；标“存疑”与低置信度条目须人工复核。OCR 错字可能影响个别字段，关键结论请核对原文页码。</li>
</ul>
<div class="foot">医案智控 MRQC · 本报告由系统自动生成 · {_e(case.get('id'))}</div>
</div></body></html>"""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(html_doc)
    return out_path


def build_docx(case, run, result, findings, facts, seg, stages, out_path):
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    style = doc.styles['Normal']
    style.font.name = 'Microsoft YaHei'
    style.font.size = Pt(10)

    h = doc.add_heading('病历质量智能质控报告', level=0)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p = doc.add_paragraph(f"报告编号：{run.get('id')}    质控模式：{run.get('mode')}    生成时间："
                          f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    patient = facts.get('patient', {})
    diag = facts.get('diagnoses', {})
    doc.add_heading('一、病例摘要', level=1)
    t = doc.add_table(rows=4, cols=4)
    t.style = 'Table Grid'
    vals = [['患者', f"{patient.get('name','')} {patient.get('sex','')} {patient.get('age_homepage','')}岁",
             '住院号', patient.get('record_no', '')],
            ['科室', patient.get('dept', ''), '页数', f"{case.get('page_count', '')} 页"],
            ['入院时间', result.get('admission_time', ''), '出院时间', result.get('discharge_time', '')],
            ['主要诊断', diag.get('primary', ''), '质控模式',
             {'standard': '标准', 'fast': '快速'}.get(run.get('mode'), run.get('mode', ''))]]
    for i, row in enumerate(vals):
        for j, v in enumerate(row):
            t.cell(i, j).text = str(v)

    doc.add_heading('二、质控结论', level=1)
    if _quality_note(result):
        doc.add_paragraph(_quality_note(result))
    doc.add_paragraph(result.get('grade_reason', ''))
    doc.add_paragraph(f"总分：{result.get('score')} / 100    质量等级：{result.get('grade')}    "
                      f"风险等级：{result.get('risk')}")
    c = result.get('counts', {})
    doc.add_paragraph(f"缺陷总数 {c.get('total',0)} 项（严重 {c.get('severe',0)}，一般 {c.get('general',0)}，"
                      f"轻微 {c.get('minor',0)}）；单项否决 {c.get('veto',0)} 项，乙级条款 {c.get('grade_yi',0)} 项，"
                      f"丙级条款 {c.get('grade_bing',0)} 项；已脱敏 {(result.get('deident') or {}).get('total',0)} 处身份标识。")

    doc.add_heading('三、分项评价', level=1)
    t = doc.add_table(rows=1, cols=4)
    t.style = 'Table Grid'
    for j, v in enumerate(['评价维度', '风险等级', '问题数', '扣分']):
        t.rows[0].cells[j].text = v
    for x in result.get('evaluations', []):
        cells = t.add_row().cells
        cells[0].text = x['name']
        cells[1].text = x['risk']
        cells[2].text = str(x['count'])
        cells[3].text = str(x['deduction'])

    ins = result.get('insurance') or {}
    ins_cat = ins.get('catalog') or {}
    ins_stats = ins.get('stats') or {}
    doc.add_heading('四、医保用药合规核查', level=1)
    doc.add_paragraph(f"目录：{ins_cat.get('source_name', '')}（{ins_cat.get('version', '')}）；"
                      f"识别医嘱 {ins_stats.get('order_pages', 0)} 页，匹配目录药品 "
                      f"{ins_stats.get('matched', 0)} 种，其中有限定支付范围 "
                      f"{ins_stats.get('limited', 0)} 种。医保用药提示不计入病历质量分。")
    t = doc.add_table(rows=1, cols=5)
    t.style = 'Table Grid'
    for j, v in enumerate(['药品', '剂型', '医保类别', '目录限定支付范围', '页码']):
        t.rows[0].cells[j].text = v
    for x in (ins.get('matched') or []):
        cells = t.add_row().cells
        cells[0].text = str(x.get('name') or '')
        cells[1].text = str(x.get('form') or '')
        cells[2].text = (x.get('class') or '') + '类'
        cells[3].text = x.get('note') or '无'
        cells[4].text = f"第{x.get('page')}页"

    doc.add_heading('五、缺陷明细', level=1)
    t = doc.add_table(rows=1, cols=7)
    t.style = 'Table Grid'
    for j, v in enumerate(['#', '缺陷', '程度', '位置', '原文依据', '修改建议', '复核']):
        t.rows[0].cells[j].text = v
    for i, f in enumerate(findings, 1):
        cells = t.add_row().cells
        cells[0].text = str(i)
        cells[1].text = f.get('title', '')
        cells[2].text = f"{ {'严重':'高','一般':'中','轻微':'低'}.get(f.get('severity'), f.get('severity')) } / 扣{f.get('deduction','')}分"
        cells[3].text = f"第{f.get('page','-')}页 {f.get('doc','')}"
        cells[4].text = (f.get('evidence') or '')[:180]
        cells[5].text = f.get('suggestion') or ''
        cells[6].text = {'pending': '待复核', 'confirmed': '已确认', 'rejected': '误报'}.get(
            f.get('review_status'), '待复核')

    doc.add_heading('六、出院诊断与编码', level=1)
    t = doc.add_table(rows=1, cols=3)
    t.style = 'Table Grid'
    for j, v in enumerate(['主诊断', '诊断名称', '匹配编码']):
        t.rows[0].cells[j].text = v
    for d in diag.get('list', []):
        cells = t.add_row().cells
        cells[0].text = '是' if d.get('primary') else ''
        cells[1].text = d.get('name', '')
        cells[2].text = d.get('code') or '未匹配'

    doc.add_heading('七、方法与局限', level=1)
    doc.add_paragraph('形式质控依据《院内病历质量检查评分规则（2021版配置）》《病历书写基本规范》'
                      '《住院病案首页数据填写质量规范（暂行）》《病案管理质量控制指标（2021年版）》等规则化判定；'
                      '内涵质控结合病历检索、ICD-10、药品知识与时限工具核验，并给出页码与原文依据。')
    doc.add_paragraph('评分按院表100分制：甲级≥90分、乙级80–89.9分、丙级<80分；单项否决合并扣10分且不累积，'
                      '存在单项否决不得评为甲级。')
    doc.add_paragraph('医保用药依据《国家基本医疗保险、生育保险和工伤保险药品目录（2025年）》备注栏与'
                      '医保智能监管“两库”框架核查，仅为支付合规提示，不计入病历质量分。')
    doc.add_paragraph('本报告为机器辅助质控结果，不替代病案质控专家终审。标“存疑”及低置信度条目须人工复核；'
                      'OCR 错字可能影响个别字段，关键结论请核对原文。')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    doc.save(out_path)
    return out_path


def export_json(case, run, result, findings, facts, seg, stages):
    return {'case': case, 'run': {k: v for k, v in run.items() if k != 'result'},
            'result': result, 'findings': findings, 'facts': facts,
            'documents': seg['docs'], 'stages': stages}
