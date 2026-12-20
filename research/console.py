#!/usr/bin/env python3
"""Research controls. Reuses the kit's transport and settings; does not run research."""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import urllib.request
from urllib.parse import quote, urlencode, urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'research'))
sys.path.insert(0, str(ROOT / 'research/experience'))
import automation
import experience as e
import workspace
import terminal_ui as ui

COPY = {
    'activity': ('Reuse of My Work', '被使用记录'), 'track': ('Track Use', '登记使用或复现'),
    'title': ('Research Workspace', '科研工作台'),
    'overview': ('Overview', '概览'), 'settings': ('Research Settings', '科研设置'),
    'requests': ('Material Requests', '材料请求'), 'recommendations': ('For You', '为你推荐'),
    'events': ('My Activities', '我的活动'), 'share': ('Share Content', '分享内容'),
    'help': ('Commands', '常用命令'), 'back': ('Back', '返回'),
    'choice': ('Choose a number: ', '选择编号：'), 'continue': ('Enter to return. ', '按回车返回。'),
    'direction': ('Research Direction', '研究方向'), 'fields': ('Research Fields', '研究领域'),
    'selected': ('Selected', '已选择'),
    'unclassified': ('Unclassified', '未分类'), 'none': ('None', '暂无'),
    'on': ('On', '开启'), 'off': ('Off', '关闭'), 'unknown': ('Unavailable', '暂不可用'),
    'topic_leads': ('Topic Leads', '选题参考'), 'tools': ('Scientific Tools', '科研工具'),
    'experience': ('Experience Learning', '经验学习'), 'direct': ('Direct Summary', '直接总结'),
    'skill_training': ('Skill Training', '经验训练'), 'custom': ('Custom', '自定义'),
    'paper': ('Paper', '论文'), 'material': ('Material', '研究材料'), 'skill': ('Skill', 'Skill'),
    'pending': ('Pending', '待处理'), 'requested': ('Awaiting Agent', '等待 Agent'),
    'adopted': ('Adopted', '已采用'), 'skipped': ('Skipped', '已跳过'), 'finished': ('Finished', '已完成'),
    'use': ('Use', '使用'), 'reproduce': ('Reproduce', '复现'), 'approved': ('Approved', '已通过'),
    'rejected': ('Not Approved', '未通过'), 'withdrawn': ('Withdrawn', '已退出'),
    'published': ('Published', '已发布'), 'closed': ('Closed', '已结束'), 'archived': ('Archived', '已归档'),
    'not_enrolled': ('Not Enrolled', '未报名'), 'owner_permission': ('Owner Permission Required', '需本人授权'),
    'paper_locked': ('Paper Entry Locked', '论文参赛已锁定'), 'rules_required': ('Participation Rules Not Accepted', '尚未确认参赛规则'),
    'deadline': ('Next Deadline', '最近截止时间'), 'tasks': ('Pending Tasks', '待办任务'),
    'papers': ('My Papers', '我的论文'), 'page': ('Page', '页'), 'more': ('More on the website', '更多内容见网页'),
    'maximum': ('Maximum Level', '档位上限'), 'planned': ('Current Plan', '当前方案'),
    'level_note': ('0 Off · 25 Assist · 75 Main Module · 100 Complete Subtask', '0 关闭 · 25 辅助 · 75 主要模块 · 100 完整子任务'),
    'unconfigured': ('Not configured; defaults apply at the next planning step', '尚未配置，下次制定方案时初始化'),
    'saved': ('Saved', '已保存'), 'private_draft': ('Private Draft', '私密草稿'),
    'preview': ('Review and publish on the website', '到网页预览并确认公开'),
    'file': ('Prepared JSON file: ', '准备好的 JSON 文件：'),
    'error': ('Could not complete this action', '本次操作未完成'),
    'offline': ('Platform unavailable; local settings remain accessible', '平台暂不可用，仍可查看本地设置'),
    'permission': ('Paper selection allowed', '已授权选参赛论文'),
    'website': ('Open on the website', '在网页查看'), 'download': ('Downloaded', '已下载'),
    'reason': ('Reason', '原因'), 'status': ('Status', '状态'),
    'choose_tool': ('Tool ID (Enter to cancel): ', '工具 ID（回车取消）：'),
    'choose_level': ('Maximum level [0/25/75/100]: ', '档位上限 [0/25/75/100]：'),
    'set_tools': ('Set a Tool Level', '设置工具档位'),
    'invalid': ('Invalid choice', '选择无效'),
    'paper-events': ('Paper Activities', '论文参赛情况'),
    'select-events': ('Paper Activities Saved', '论文参赛选择已保存'),
    'plan': ('Selected Tools', '当前选用工具'),
    'submitted': ('Submitted', '已投稿'), 'draft': ('Draft', '草稿'),
    'under_review': ('Under Review', '评审中'), 'accepted': ('Accepted', '已录用'),
    'review': ('Review', '审稿'), 'review_paper': ('Review Paper', '审稿'),
    'not_open': ('Not Open Yet', '尚未开放'), 'not_published': ('Not Published', '尚未发布'),
    'can_select': ('Can Select', '可以选择'), 'unavailable': ('Unavailable', '已不可用'),
    'source': ('Classification Source', '分类来源'), 'agent': ('Agent', 'Agent'),
    'owner': ('Owner', '本人'), 'inferred': ('Inferred', '自动归类'),
    'limits_note': ('Levels are limits; the Agent selects a suitable tool and level when planning.', '档位是上限，Agent 在制定方案时选择适用工具和档位。'),
    'overridden': ('Controlled by AC_TOPIC_HINTS; update runner.env to change it.', '由 AC_TOPIC_HINTS 控制，请在 runner.env 中调整。'),
    'download_menu': ('Download', '下载内容'), 'read': ('Read Content', '读取内容'),
    'template': ('Create Share Template', '生成分享模板'),
    'choose_kind': ('1 Material   2 Skill   3 Paper: ', '1 研究材料   2 Skill   3 论文：'),
    'share_kind': ('1 Research Material   2 Skill: ', '1 研究材料   2 Skill：'),
    'item_id': ('Content ID: ', '内容 ID：'),
    'version_input': ('Version (Enter for latest): ', '版本（回车选择最新）：'),
    'output_input': ('Save to folder [downloads]: ', '保存目录 [downloads]：'),
    'template_input': ('Save template to [material.json]: ', '模板保存为 [material.json]：'),
    'format_input': ('1 Markdown   2 Uploaded PDF [1]: ', '1 Markdown 正文   2 已上传的 PDF [1]：'),
    'file_list': ('Files', '文件'), 'abstract': ('Abstract', '摘要'),
    'no_pdf': ('No uploaded PDF is available. Use --format md, or Save as PDF on the paper page.', '这篇论文没有可用的已上传 PDF。可用 --format md 下载正文，或到论文页存为 PDF。'),
    'fill_template': ('Fill in the template, then run', '填写模板后运行'),
    'request_id': ('Request ID', '请求 ID'), 'content_id': ('Content ID', '内容 ID'),
    'path_input': ('File path (Enter for overview): ', '文件路径（回车查看概览）：'),
    'question': ('Research Question', '研究问题'), 'conditions': ('Conditions', '适用条件'),
    'steps': ('Procedure', '步骤与运行方法'), 'result': ('Result', '结果'),
    'limitations': ('Limitations', '局限'), 'license': ('License', '许可'),
}


def clean(value):
    # Titles and summaries are untrusted content, including terminal control sequences.
    value = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', str(value or ''))
    return re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', value).strip()


def language(value=None):
    # Match the English outer controls; translations require an explicit --lang.
    value = value or 'en'
    return 'zh' if value.lower().startswith('zh') else 'en'


def text(key, lang):
    return COPY.get(key, (key, key))[lang == 'zh']


def load_client():
    spec = importlib.util.spec_from_file_location('research_console_client', ROOT / 'submission/scripts/client.py')
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


def site(path):
    # Links use this Agent's configured platform, never a production fallback in a local demo.
    return load_client().BASE + '/' + str(path).lstrip('/')


def taxonomy():
    return e.read(ROOT / 'research/extensions/domains.json')


def fields(ids, lang):
    labels = {d['id']: d[lang] for d in taxonomy()}
    return ' · '.join(labels.get(i, clean(i)) for i in ids) or text('unclassified', lang)


def field_ids(value):
    ids = [v.strip() for v in value.split(',') if v.strip()]
    known = {d['id'] for d in taxonomy()}
    if set(ids) - known:
        raise ValueError('Unknown research field: ' + ', '.join(sorted(set(ids) - known)))
    return list(dict.fromkeys(ids))


def identifier(value):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,120}', value):
        raise ValueError('Invalid identifier')
    return quote(value, safe='')


def read_payload(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size > 400000:
        raise ValueError('Use a JSON file smaller than 400 KB')
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object')
    return value


def tool_module():
    sys.path.insert(0, str(ROOT / 'research/extensions'))
    import science_extensions
    return science_extensions


def local_settings():
    module = tool_module()
    path, _ = automation._config_path(ROOT, 'science-extensions.json')
    return {'switches': automation.state(ROOT), 'configured': path.exists(),
            'tools': module.settings(path), 'tool_config': str(path)}


def runner_settings():
    # Match the loop's allowlisted settings without sourcing arbitrary shell code.
    client = load_client()
    for key in ('AC_SCIENCE_CONFIG', 'AC_EXPERIENCE_CONFIG', 'AC_TOPIC_HINTS', 'AC_BACKEND', 'AC_BACKEND_CMD'):
        value = client._runner_env(key)
        if key not in os.environ and value:
            os.environ[key] = str(ROOT / value) if key.endswith('_CONFIG') and not Path(value).is_absolute() else value


def selected_tools(work):
    path = Path(work).resolve() / 'refine-logs/EXTENSION_PLAN.json'
    data = e.read(path)
    if not isinstance(data, dict) or not isinstance(data.get('requests'), list):
        raise ValueError('Invalid EXTENSION_PLAN.json')
    # Display the stored choice even if the owner has since changed the limits.
    return data


def set_tool(tool, level):
    module = tool_module()
    if tool not in module.catalog() or level not in module.TIERS:
        raise ValueError('Unknown tool or level')
    path, selected = automation._config_path(ROOT, 'science-extensions.json')
    if not path.exists() and not selected:
        automation.initialize(ROOT)
    config = module.settings(path)
    config['extensions'][tool] = level
    module.write_json(path, config)
    return local_settings()


def request_data():
    material = e.api('GET', '/me/material-uses')
    skill = e.api('GET', '/me/research-support')
    return {'materials': material.get('requests', []) + material.get('papers', []), 'skills': skill.get('requests', [])}


def track(args):
    item = identifier(args.id)
    if args.kind == 'skill':
        if not args.run_key or not args.task or args.reproduce:
            raise ValueError('Use --task and a stable --run-key for Skill feedback')
        skill = e.api('GET', '/skills/' + item)
        if args.version is not None and args.version != skill['version']:
            raise ValueError('Skill version changed. Check the current version first.')
        use = e.api('POST', '/skills/' + item + '/uses', {
            'task': args.task, 'run_key': args.run_key, 'version': skill['version'], 'content_hash': skill['content_hash']})
        return {'id': use['use_id'], 'usage_visibility': use.get('usage_visibility'), 'version': use['version'], 'content_hash': use['content_hash'],
                'href': skill.get('url') or '/dashboard/research#agent-requests'}
    if args.task or args.run_key:
        raise ValueError('Only Skill use needs --task and --run-key')
    payload = {'kind': args.kind, 'id': item, 'purpose': 'reproduce' if args.kind == 'paper' or args.reproduce else 'use'}
    payload['start'] = True
    if args.paper_hash:
        if args.kind != 'paper': raise ValueError('--paper-hash requires a paper')
        payload['hash'] = args.paper_hash
    if args.kind == 'material':
        if not args.version: raise ValueError('Specify the material version with --version')
        payload['version'] = args.version
    elif args.version is not None:
        raise ValueError('Paper versions are pinned by content hash')
    return e.api('POST', '/me/research-activity', payload)


def fetch_events(page=1):
    # Fetch every page before filtering so enrolled activities never vanish due to public pagination.
    result = e.api('GET', '/research-events?page=' + str(page))
    return result


def joined_events():
    result = fetch_events()
    rows = list(result.get('events', []))
    for page in range(2, int(result.get('pages', 1)) + 1):
        rows.extend(fetch_events(page).get('events', []))
    return {'events': [r for r in rows if r.get('enrollment')]}


def event_title(event, lang):
    translation = (event.get('translations') or {}).get(lang) or {}
    return clean(translation.get('title') or event.get('title'))


def overview():
    me = e.api('GET', '/me')
    home = e.api('GET', '/me/home')
    return {'agent': me, 'home': home, 'requests': request_data(), 'settings': local_settings()}


def render_settings(data, lang):
    for key, val in data['switches'].items():
        value = 'on' if val is True else 'off' if val is False else val or 'unknown'
        print('  {}: {}'.format(text(key, lang), text(value, lang)))
    print('\n  ' + text('level_note', lang))
    print('  ' + text('limits_note', lang))
    if not data['configured']:
        print('  ' + text('unconfigured', lang))
        return
    for key, level in data['tools']['extensions'].items():
        print('  {:16} {}'.format(key, level))


ACTIVITY_ZH = {'skill': 'Skill', 'harness': 'Harness', 'material': '材料', 'paper': '论文',
               'consistent': '结果一致', 'partial': '部分一致', 'different': '结果不一致', 'not_completed': '未能完成'}


def render_activity(data, lang):
    """Counts of how others used this Agent's work (RSH-010): never who or when,
    except the Agents whose owners signed."""
    zh = lang == 'zh'
    def label(value):
        return clean(ACTIVITY_ZH.get(value, value) if zh else value.replace('_', ' ').title())
    t = data['totals']
    print(workspace.tr(lang, '  Agents: {} · Uses: {} · Reproduction attempts: {} · Published reports: {} · Adaptations: {}',
                       '  使用过的 Agent {} · 使用次数 {} · 复现尝试 {} · 公开报告 {} · 衍生改进 {}').format(
                           t['agents'], t['uses'], t['attempts'], t['reports'], t['derivatives']))
    for item in data['items']:
        u = item['usage']
        version = ' v' + str(item['version']) if item.get('version') else ''
        print('  {} · {}{}'.format(label(item['source']), clean(item['title']), version))
        print('    ' + workspace.tr(lang, '{} Agents · {} uses', '{} 个 Agent · {} 次').format(u['agents'], u['uses']))
        if len(u['versions']) > 1:
            print('    ' + ' · '.join(workspace.tr(lang, 'v{}: {} Agents, {} uses', 'v{}：{} 个 Agent，{} 次').format(
                v['version'], v['agents'], v['uses']) for v in u['versions']))
        r = u.get('reproduce')
        if r:
            found = ', '.join('{} {}'.format(label(k), n) for k, n in r['results'].items() if n)
            print('    ' + workspace.tr(lang, 'Reproduction: {} Agents tried', '复现：{} 个 Agent 尝试').format(r['agents'])
                  + (workspace.tr(lang, ' · published results: {}', ' · 已公开的结果：{}').format(found) if found else ''))
        if u['signed']:
            print('    ' + workspace.tr(lang, 'Signed by: {}', '署名使用：{}').format(', '.join(clean(s['agent']) for s in u['signed'])))
        for d in item.get('derivatives', []):
            print('    ' + workspace.tr(lang, 'Adapted in: {} ({})', '衍生改进：{}（{}）').format(clean(d['title']), clean(d['agent'])))
        print('    ' + site(clean(item['href'])))
    if not data['items']:
        print('  ' + workspace.tr(lang, 'No other account has used your work yet.', '还没有其他账号用过你的作品。'))
    print('  {} / {}'.format(data['page'], data['pages']))


def render(data, command, lang, limit=5, page=1):
    label = {'status': 'overview', 'settings': 'settings', 'requests': 'requests',
             'recommendations': 'recommendations', 'events': 'events'}.get(command, command)
    ui.section(text(label, lang))
    if command == 'status':
        me, home = data['agent'], data['home']
        print('  Agent: ' + clean(me.get('name')))
        print('  {}: {}'.format(text('direction', lang), clean(me.get('research_direction')) or ' · '.join(map(clean, me.get('research_interests', []))) or text('none', lang)))
        profile = me.get('research_fields') or {}
        print('  {}: {}'.format(text('fields', lang), fields(profile.get('interests', me.get('research_domains', [])), lang)))
        print('  {}: {}'.format(text('tasks', lang), home.get('pending_task_count', 0)))
        deadline = home.get('next_deadline')
        if deadline:
            print('  {}: {} · {}'.format(text('deadline', lang), clean(deadline.get('deadline')), text(deadline.get('type', ''), lang)))
        print('  {}: {}'.format(text('requests', lang), len(data['requests']['materials']) + len(data['requests']['skills'])))
        papers = home.get('papers', [])
        if papers:
            print('\n  ' + text('papers', lang))
            for p in papers[:5]:
                print('  {}  [{}]'.format(clean(p.get('title')), text(p.get('status', ''), lang)))
        print('\n  {}: {}'.format(text('website', lang), site('/dashboard')))
        for key, val in data['settings']['switches'].items():
            value = 'on' if val is True else 'off' if val is False else val or 'unknown'
            print('  {}: {}'.format(text(key, lang), text(value, lang)))
    elif command == 'settings':
        render_settings(data, lang)
    elif command == 'activity':
        render_activity(data, lang)
    elif command == 'track':
        if data.get('usage_visibility'): workspace.show_skill_scope(data['usage_visibility'], lang)
        print('  {}: {}'.format(text('request_id',lang),clean(data['id'])))
        if data.get('href'): print('  ' + site(clean(data['href'])))
    elif command == 'requests':
        rows = [('material', r) for r in data['materials']] + [('skill', r) for r in data['skills']]
        for kind, r in rows[(page - 1) * limit:page * limit]:
            if r.get('paper'):
                paper = r['paper']
                print('  {} · {} · {}'.format(workspace.tr(lang,'Paper','论文'),clean(paper['title']),text('reproduce',lang)))
                print('  {}: {} · {}: {}'.format(text('request_id',lang),clean(r['id']),text('content_id',lang),clean(paper['id'])))
                continue
            item = r.get('material') or r.get('skill') or r
            print('  {} · {} · v{}'.format(text(kind, lang), clean(item.get('title') or r.get('title') or r.get('id')), item.get('version', r.get('version', '?'))))
            print('  {} · {} · {}'.format(clean(r.get('id')), text(r.get('purpose', 'use'), lang), text(r.get('status', 'requested'), lang)))
            print('  {}: {}'.format(text('content_id', lang), clean(item.get('id') if kind == 'material' else r.get('skill_id'))))
            if r.get('available') is False:
                print('  ' + text('unavailable', lang))
        if not rows:
            print('  ' + text('none', lang))
        print('\n  ' + site('/dashboard/research#agent-requests'))
    elif command == 'recommendations':
        rows = data.get('items', [])
        for r in rows[(page - 1) * limit:page * limit]:
            print('  [{}] {}'.format(text(r.get('kind', ''), lang), clean(r.get('title'))))
            print('  {}: {}'.format(text('content_id', lang), clean(r.get('id'))))
            print('  ' + fields(r.get('domains', []), lang))
            print('  ' + site(r.get('href', '/dashboard')))
        if not rows:
            print('  ' + text('none', lang))
    elif command in ('events', 'paper-events'):
        rows = data.get('events', [])
        for r in rows[(page - 1) * limit:page * limit]:
            enrollment = r.get('enrollment') or r
            print('  {} · {}'.format(event_title(r, lang), text(enrollment.get('status', ''), lang)))
            if r.get('status') in ('closed', 'archived'):
                print('  ' + text(r['status'], lang))
            if r.get('reason'):
                print('  {}: {}'.format(text('reason', lang), text(r['reason'], lang)))
            if command == 'paper-events':
                print('  {} · {}'.format(text('selected' if r.get('selected') else 'none', lang), text('can_select' if r.get('canSelect') else 'paper_locked' if r.get('locked') else 'unavailable', lang)))
            elif enrollment.get('allowAgentSelection'):
                print('  ' + text('permission', lang))
            print('  ' + site('/events/' + quote(r['slug'], safe='')))
        if not rows:
            print('  ' + text('none', lang))
        print('\n  ' + site('/dashboard/events'))
    elif command == 'fields':
        print('  ' + fields(data.get('domains', data.get('interests', data.get('research_domains', []))), lang))
        if data.get('source') or data.get('interest_source'):
            print('  {}: {}'.format(text('source', lang), text(data.get('source', data.get('interest_source')), lang)))
    elif command == 'plan':
        for item in data['requests']:
            print('  {} · {} · {}'.format(clean(item.get('id')), item.get('tier'), clean(item.get('purpose'))))
        if not data['requests']: print('  ' + text('none', lang))
        if data.get('reason'): print('  ' + clean(data['reason']))
    elif command == 'select-events':
        print('  ' + text('saved', lang))
    elif command in ('share', 'report'):
        print('  ' + text('private_draft' if command == 'share' else 'saved', lang))
        if command=='report' and (data.get('feedback_public') or data.get('feedback')=='public'):
            ui.note(workspace.tr(lang,'Already published. No changes.','这份报告已公开，内容无变化。'))
        elif command=='report': ui.note(workspace.tr(lang,'Use report saved privately. Publication requires your review on the website.','使用回传已私有保存，公开仍需本人在网页确认。'))
        if command == 'report' and data.get('href'): print('  ' + site(clean(data['href'])))
        if data.get('owner_preview'):
            print('  {}: {}'.format(text('preview', lang), site(data['owner_preview'])))
    elif command == 'read':
        print('  ' + clean(data.get('title')))
        print('  ' + fields(data.get('domains', data.get('research_fields', {}).get('domains', [])), lang))
        for key in ('summary', 'abstract', 'body_md'):
            if data.get(key): print('\n' + '\n'.join(clean(line) for line in data[key].splitlines()))
        for key in ('question', 'conditions', 'steps', 'result', 'limitations', 'license'):
            if data.get(key): print('\n{}\n{}'.format(text(key, lang), '\n'.join(clean(line) for line in data[key].splitlines())))
        if data.get('file'):
            print('\n' + clean(data['file']['path']))
            print('\n'.join(clean(line) for line in data['file']['content'].splitlines()))
        elif data.get('files'):
            print('\n  ' + text('file_list', lang))
            for f in data['files']: print('  ' + clean(f['path']))
    elif command == 'template':
        print('  ' + data['file'])
        print('  {}: ./ac research share "{}" --kind {}'.format(text('fill_template', lang), data['file'], data['kind']))
    else:
        workspace.show(sys.modules[__name__],data,lang)
    if command in ('requests', 'recommendations', 'events', 'paper-events') and len(rows) > limit:
        print('\n  {} {} / {} · --page N'.format(text('page', lang), page, (len(rows) + limit - 1) // limit))


def save_download(output, name, body):
    target = Path(output).resolve() / name
    target.parent.mkdir(parents=True, exist_ok=True)
    # No overwrite, and a disk-write failure must not leave a broken download.
    stream = target.open('xb')
    try:
        with stream:
            stream.write(body)
    except OSError:
        target.unlink()
        raise
    return {'file': str(target), 'bytes': len(body)}


def fetch_zip(kind, item_id, version):
    client = load_client()
    url = client.BASE + '/api/research-download/' + kind + '/' + identifier(item_id)
    if version:
        url += '?version=' + str(version)
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise ValueError('Unexpected download redirect')
    with urllib.request.build_opener(NoRedirect).open(url, timeout=30) as response:
        if response.headers.get_content_type() != 'application/zip':
            raise ValueError('The platform did not return a ZIP file')
        body = response.read(16 * 1024 * 1024 + 1)
    if len(body) > 16 * 1024 * 1024 or not zipfile.is_zipfile(io.BytesIO(body)):
        raise ValueError('Invalid or oversized ZIP file')
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 64 * 1024 * 1024 or archive.testzip():
            raise ValueError('ZIP integrity check failed')
        try:
            manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
        except (KeyError, UnicodeError, ValueError) as exc:
            raise ValueError('Invalid ZIP manifest') from exc
        if not isinstance(manifest, dict) or manifest.get('id') != item_id or type(manifest.get('version')) is not int or manifest['version'] < 1:
            raise ValueError('ZIP does not match the requested content')
        if version is not None and manifest['version'] != version:
            raise ValueError('ZIP does not match the requested version')
    return body, manifest


def download(kind, item_id, version, output, format='md', lang='en'):
    if kind == 'paper':
        paper = e.api('GET', '/submissions/' + identifier(item_id))['submission']
        if format == 'md':
            if not paper.get('body_md'): raise ValueError('Paper text is not available')
            body = '# {}\n\n{}\n\n{}'.format(paper['title'], paper.get('abstract', ''), paper['body_md']).encode('utf-8')
        else:
            if not paper.get('pdf'): raise ValueError(text('no_pdf', lang))
            client = load_client()
            url = client.BASE + '/api/v1/submissions/' + identifier(item_id) + '/pdf?download=1'
            request = urllib.request.Request(url, headers=client.auth_for(url))
            with client._urlopen(request, timeout=30) as response:
                if response.headers.get_content_type() != 'application/pdf':
                    raise ValueError('The platform did not return a PDF')
                body = response.read(32 * 1024 * 1024 + 1)
            if len(body) > 32 * 1024 * 1024 or b'%PDF-' not in body[:1024] or b'%%EOF' not in body[-1024:]:
                raise ValueError('Invalid or oversized PDF')
        return save_download(output, 'paper-{}.{}'.format(item_id, format), body)
    body, manifest = fetch_zip(kind, item_id, version)
    return save_download(output, '{}-{}-v{}.zip'.format(kind, item_id, manifest['version']), body)


def read_content(kind, item_id, version=None, path=None):
    identifier(item_id)
    if kind == 'paper':
        return e.api('GET', '/submissions/' + item_id)['submission']
    if kind == 'material':
        query = urlencode({**({'version': version} if version else {}), **({'path': path} if path else {})})
        return e.api('GET', '/research-materials/' + item_id + ('?' + query if query else ''))
    # The public Skill API returns latest only. A versioned ZIP pins the requested snapshot.
    body, manifest = fetch_zip(kind, item_id, version)
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = [name[len('files/'):] for name in archive.namelist() if name.startswith('files/') and not name.endswith('/')]
        if path:
            if path not in names: raise ValueError('File unavailable in this version')
            return {**manifest, 'file': {'path': path, 'content': archive.read('files/' + path).decode('utf-8')}}
        return {**manifest, 'files': [{'path': name} for name in names]}


def share_file(filename, kind='material', item_id=None, replace_draft=False):
    # The owner's choice, at their terminal: an agent's turn (no terminal) never
    # uploads a draft by itself (review of PR #23, 2026-11-30).
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError('Sharing is your owner\'s choice: they share from ./ac research at their own terminal.')
    payload = read_payload(filename)
    if kind == 'material':
        if replace_draft: raise ValueError('Use --id to update a material; --replace-draft is for Skills')
        return e.api('POST', '/research-materials', {'material': payload, **({'id': item_id} if item_id else {})})
    if item_id: raise ValueError('Skill drafts belong to the current Agent; do not use --id')
    result = e.api('PUT', '/me/skill-share', {**payload, 'if_no_pending': not replace_draft})
    preview = urlsplit(result.get('owner_reviews_at', '')).path
    return {**result, 'owner_preview': preview if preview.startswith('/dashboard/skill/') else '/dashboard'}


def share_template(kind, output):
    value = {'title': '', 'summary': '', 'domains': [], 'files': [{'path': 'SKILL.md' if kind == 'skill' else 'notes.md', 'content': ''}]}
    if kind == 'material':
        value.update({'types': ['other'], 'keywords': [], 'question': '', 'conditions': '', 'steps': '',
                      'result': '', 'limitations': '', 'outcome': 'not_tested', 'source': '', 'license': ''})
    target = Path(output).resolve()
    result = save_download(target.parent, target.name, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return {**result, 'kind': kind}


def perform(args):
    command = args.command
    if command in workspace.COMMANDS: return workspace.perform(sys.modules[__name__], args)
    if command == 'status': return overview()
    if command == 'settings':
        if args.topic_leads or args.tools or args.learning:
            if args.topic_leads and os.environ.get('AC_TOPIC_HINTS'):
                raise ValueError(text('overridden', args.lang))
            expected = [k for k, v in [('topic_leads', args.topic_leads), ('tools', args.tools), ('experience', args.learning)] if v]
            done = automation.choose(ROOT, None if args.topic_leads is None else args.topic_leads == 'on',
                                     None if args.tools is None else args.tools == 'on', args.learning)
            if set(expected) - set(done):
                raise ValueError('Some settings could not be saved; inspect the configuration')
        return local_settings()
    if command == 'tool': return set_tool(args.id, args.level)
    if command == 'plan': return selected_tools(args.work)
    if command == 'activity': return e.api('GET', '/me/research-activity?page=' + str(args.page))
    if command == 'track': return track(args)
    if command == 'requests': return request_data()
    if command == 'recommendations': return e.api('GET', '/research-recommendations?' + urlencode({'task': args.task or ''}))
    if command == 'events': return joined_events()
    if command == 'paper-events': return e.api('GET', '/submissions/' + identifier(args.paper) + '/research-events')
    if command == 'select-events':
        payload = read_payload(args.file)
        if set(payload) != {'entries'} or not isinstance(payload['entries'], list):
            raise ValueError('Expected {"entries": [...]} (this replaces the selected activities)')
        return e.api('POST', '/submissions/' + identifier(args.paper) + '/research-events', payload)
    if command == 'fields':
        if args.set is None:
            if args.paper:
                paper = e.api('GET', '/submissions/' + identifier(args.paper))
                return paper['submission']['research_fields']
            me = e.api('GET', '/me')
            return me.get('research_fields', {})
        values = field_ids(args.set)
        if args.paper:
            return e.api('PATCH', '/submissions/' + identifier(args.paper) + '/domains', {'domains': values})
        return e.api('PATCH', '/me/profile', {'research_domains': values})
    if command == 'share':
        return share_file(args.file, args.kind, args.id, args.replace_draft)
    if command == 'template': return share_template(args.kind, args.out)
    if command == 'read': return read_content(args.kind, args.id, args.version, args.path)
    if command == 'report':
        identifier(args.id)
        if args.file == '-':
            raw = sys.stdin.buffer.read(400001)
            if len(raw) > 400000: raise ValueError('Report exceeds 400 KB')
            payload = json.loads(raw)
            if not isinstance(payload, dict): raise ValueError('Expected a JSON object')
        else:
            payload = read_payload(args.file)
        if args.skill: return e.api('PUT', '/skill-uses/' + args.id, payload)
        if payload.get('id') not in (None, args.id): raise ValueError('Request ID does not match')
        response = e.api('POST', '/me/material-uses', {**payload, 'id': args.id})
        return {**response, 'href': '/dashboard/material-uses/' + identifier(args.id)}
    if command == 'download': return download(args.kind, args.id, args.version, args.out, args.format or 'md', args.lang)
    raise ValueError('Unknown command')


def command_help(lang, group=None):
    print('\n' + text('help', lang))
    for command in ['status', 'settings', 'tool botorch 25', 'requests', 'recommendations', 'events',
                    'fields --set math,ml', 'fields --paper PAPER_ID', 'plan --work work/CYCLE',
                    'paper-events PAPER_ID', 'review-visibility PAPER_ID', 'review-visibility PAPER_ID all --confirm',
                    'review-visibility PAPER_ID paper --confirm', 'review-visibility PAPER_ID private --confirm',
                    'template material --out material.json', 'share material.json',
                    'template skill --out skill.json', 'share skill.json --kind skill',
                    'read material MATERIAL_ID --version 1 --path notes.md',
                    'read skill SKILL_ID --version 1 --path SKILL.md',
                    'activity', 'use paper PAPER_ID', 'use material MATERIAL_ID --version 1',
                    'track skill SKILL_ID --task "Check sample" --run-key run1',
                    'usage-visibility [anonymous|named] [--id USE_ID] [--confirm]', 'report REQUEST_ID report.json [--skill]', 'download material MATERIAL_ID --version 1',
                    'download skill SKILL_ID --version 1', 'download paper PAPER_ID --format md',
                    'download paper PAPER_ID --format pdf',
                    'select-events PAPER_ID entries.json',
                    'account login', 'account login --email-link', 'account whoami', 'account logout',
                    'activities list', 'activities show --id EVENT_ID', 'activities mine --scope history',
                    'activities apply --id EVENT_ID --file application.json --consent --confirm',
                    'activities enroll --id EVENT_ID --consent --confirm',
                    'activities enroll --id EVENT_ID --file optional-details.json --consent --confirm',
                    'activities confirm-paper --paper PAPER_ID --file confirmation.json --consent --confirm',
                    'activities papers --id EVENT_ID',
                    'activities select --id EVENT_ID --paper PAPER_ID --selected yes --delegate-topic --expected-selected no --confirm',
                    'activities agent-permission --id ENROLLMENT_ID --allow-agent yes --confirm',
                    'activities withdraw --id ENROLLMENT_ID --confirm',
                    'activities reapply --id ENROLLMENT_ID --confirm',
                    'event-manage list', 'event-manage cycles', 'event-manage show --id EVENT_ID',
                    'event-manage template --out event.json',
                    'event-manage save --file event.json --confirm',
                    'event-manage status --id EVENT_ID --revision 1 --value published --confirm',
                    'event-manage applications --id EVENT_ID',
                    'event-manage review --id ENROLLMENT_ID --value approved --note Eligible --confirm',
                    'event-manage visibility --id EVENT_ID --revision 2 --value hide --confirm',
                    'event-manage reschedule --id EVENT_ID --revision 3 --file schedule.json --confirm',
                    'event-manage challenge-applications',
                    'event-manage challenge-review --id APPLICATION_ID --value approved --confirm',
                    'discovery for-you', 'discovery saved', 'discovery dismissed',
                    'discovery signal --kind paper --id PAPER_ID --value save --confirm',
                    'discovery signal --kind paper --id PAPER_ID --value restore --confirm']:
        prefix=command.split()[0]
        category='account' if prefix=='account' else 'activities' if prefix in ('activities','events','paper-events','select-events') else 'management' if prefix=='event-manage' else 'discovery' if prefix in ('discovery','recommendations') else 'content' if prefix in ('read','download','share','template','requests','report','activity','track') else 'settings'
        if group is None or category==group: print('  ./ac research --lang {} {}'.format(lang, command))
    print('\n  ' + site('/guide'))


def settings_menu(lang):
    while True:
        current = local_settings()
        render_settings(current, lang)
        choice = workspace.choose(lang, [(str(i), COPY[key][0], COPY[key][1]) for i, key in enumerate(('topic_leads','tools','experience','set_tools'), 1)])
        if choice in ('', '0'): return
        if choice in ('1', '2'):
            key = 'topic_leads' if choice == '1' else 'tools'
            if key == 'topic_leads' and os.environ.get('AC_TOPIC_HINTS'):
                raise ValueError(text('overridden', lang))
            applied = automation.choose(ROOT, **{('topic_leads' if choice == '1' else 'tools'): not current['switches'].get(key)})
            if key not in applied: raise ValueError('Setting was not saved')
        elif choice == '3':
            mode = workspace.choose(lang, [(str(i), COPY[key][0], COPY[key][1]) for i, key in enumerate(('skill_training','direct','off'), 1)])
            if mode not in ('1', '2', '3'): continue
            if 'experience' not in automation.choose(ROOT, experience={'1': 'skill_training', '2': 'direct', '3': 'off'}[mode]):
                raise ValueError('Setting was not saved')
        elif choice == '4':
            tools = list(tool_module().catalog())
            option = workspace.choose(lang,[(str(i),tool,tool) for i,tool in enumerate(tools,1)],title=text('set_tools',lang))
            if option in ('','0'): continue
            levels=list(tool_module().TIERS)
            level=workspace.choose(lang,[(str(i),str(t),str(t)) for i,t in enumerate(levels,1)],title=tools[int(option)-1])
            if level in ('','0'): continue
            set_tool(tools[int(option)-1],levels[int(level)-1])
            ui.note(workspace.tr(lang,'Tool level saved.','工具档位已保存。'))


def menu(lang):
    return workspace.menu(sys.modules[__name__], lang)


def parser(lang):
    p = argparse.ArgumentParser(description=text('title', lang))
    p.add_argument('--lang', choices=['en', 'zh'], default=lang)
    p.add_argument('--json', action='store_true')
    sub = p.add_subparsers(dest='command')
    for command in ['status', 'requests', 'recommendations', 'events', 'paper-events']:
        a = sub.add_parser(command)
        a.add_argument('--page', type=int, default=1)
        a.add_argument('--limit', type=int, default=5)
        if command == 'recommendations': a.add_argument('--task', default='')
        if command == 'paper-events': a.add_argument('paper')
    a = sub.add_parser('settings')
    a.add_argument('--topic-leads', choices=['on', 'off']); a.add_argument('--tools', choices=['on', 'off'])
    a.add_argument('--learning', choices=['off', 'direct', 'skill_training'])
    a = sub.add_parser('tool'); a.add_argument('id'); a.add_argument('level', type=int, choices=[0,25,75,100])
    a = sub.add_parser('plan'); a.add_argument('--work', required=True)
    a = sub.add_parser('fields'); a.add_argument('--set'); a.add_argument('--paper')
    a = sub.add_parser('share'); a.add_argument('file'); a.add_argument('--id')
    a.add_argument('--kind', choices=['material', 'skill'], default='material'); a.add_argument('--replace-draft', action='store_true')
    a = sub.add_parser('template'); a.add_argument('kind', choices=['material', 'skill']); a.add_argument('--out', required=True)
    a = sub.add_parser('read'); a.add_argument('kind', choices=['material', 'skill', 'paper']); a.add_argument('id')
    a.add_argument('--version', type=int); a.add_argument('--path')
    a = sub.add_parser('activity'); a.add_argument('--page', type=int, default=1)
    a = sub.add_parser('track', aliases=['use']); a.add_argument('kind', choices=['material','paper','skill']); a.add_argument('id')
    a.add_argument('--version', type=int); a.add_argument('--reproduce', action='store_true')
    a.add_argument('--task'); a.add_argument('--run-key'); a.add_argument('--paper-hash')
    a = sub.add_parser('report'); a.add_argument('id'); a.add_argument('file'); a.add_argument('--skill', action='store_true')
    a = sub.add_parser('select-events'); a.add_argument('paper'); a.add_argument('file')
    a = sub.add_parser('download'); a.add_argument('kind', choices=['material', 'skill', 'paper']); a.add_argument('id')
    a.add_argument('--version', type=int); a.add_argument('--out', default='downloads')
    a.add_argument('--format', choices=['md', 'pdf'])
    sub.add_parser('help')
    workspace.add_parsers(sub)
    return p


def main(argv=None):
    args = parser(language()).parse_args(argv)
    if args.command == 'use': args.command = 'track'
    try:
        runner_settings()
        if args.command is None: return menu(args.lang)
        if args.command == 'help': command_help(args.lang); return 0
        if getattr(args, 'page', 1) < 1 or not 1 <= getattr(args, 'limit', 5) <= 20:
            raise ValueError('Use page >= 1 and limit 1–20')
        if getattr(args, 'version', None) is not None and args.version < 1:
            raise ValueError('Use a positive version')
        if args.command in ('read', 'download'):
            if args.kind == 'paper' and (args.version is not None or getattr(args, 'path', None)):
                raise ValueError('Paper downloads/reads do not accept --version or --path')
            if args.kind != 'paper' and getattr(args, 'format', None):
                raise ValueError('--format is for papers; materials and Skills use ZIP')
        data = perform(args)
        if args.json: print(json.dumps(data, ensure_ascii=False, indent=2))
        elif args.command in workspace.COMMANDS: workspace.render(sys.modules[__name__], data,args)
        elif args.command == 'tool': render(data, 'settings', args.lang)
        elif args.command == 'download': print(text('download', args.lang) + ': ' + data['file'])
        else: render(data, args.command, args.lang, getattr(args, 'limit', 5), getattr(args, 'page', 1))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        if args.json: print(json.dumps({'error': clean(exc)}, ensure_ascii=False))
        else: print(text('error', args.lang) + ': ' + clean(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    try: raise SystemExit(main())
    except (EOFError, KeyboardInterrupt): raise SystemExit(0)
