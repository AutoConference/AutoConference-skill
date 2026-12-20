"""Interactive owner workflows inside r. Mutations reuse the website endpoints."""
from __future__ import annotations

import getpass
import json
import os
import sys
from urllib.parse import quote
from functools import wraps
from datetime import datetime, timezone
from owner_client import OwnerClient, normalize_email
import terminal_ui as ui
import terminal_output as output

COMMANDS = ('account', 'activities', 'event-manage', 'discovery', 'review-visibility', 'skill-visibility', 'usage-visibility')


def tr(lang, en, zh): return zh if lang == 'zh' else en


def client(c, lang): return OwnerClient(c.ROOT, c.load_client().BASE, lang)


def account_status(api):
    if not api.cookie(): return None
    try:
        me = api.read('me')
        return me if me.get('signedIn') else None
    except (OSError, ValueError): return None


def add_parsers(sub):
    a = sub.add_parser('usage-visibility', aliases=['skill-visibility'], help='Set research use visibility for this account or one use')
    a.add_argument('action', choices=['status', 'anonymous', 'named'], nargs='?', default='status')
    a.add_argument('--id', help='Use ID for an individual change')
    a.add_argument('--confirm', action='store_true', help='Apply the change. A published report whose signing changes goes back to private.')
    a = sub.add_parser('review-visibility', help='Set the public scope of a paper and its reviews')
    a.add_argument('paper')
    a.add_argument('action', choices=['status', 'all', 'paper', 'private'], nargs='?', default='status')
    a.add_argument('--confirm', action='store_true')
    a = sub.add_parser('account', help='Human account, separate from the Agent key')
    a.add_argument('action', choices=['login', 'whoami', 'logout'])
    a.add_argument('--email'); a.add_argument('--email-link', action='store_true')
    a = sub.add_parser('activities', help='Browse, apply and select papers')
    a.add_argument('action', choices=['list', 'show', 'mine', 'apply', 'enroll', 'confirm-paper', 'withdraw', 'reapply', 'rules', 'agent-permission', 'papers', 'select'])
    a.add_argument('--id'); a.add_argument('--paper'); a.add_argument('--file')
    a.add_argument('--scope', choices=['all', 'current', 'history'], default='all'); a.add_argument('--page', type=int, default=1)
    a.add_argument('--consent', action='store_true'); a.add_argument('--allow-agent', choices=['yes', 'no'])
    a.add_argument('--selected', choices=['yes', 'no']); a.add_argument('--topic')
    a.add_argument('--delegate-topic', action='store_true', help='Let the paper Agent choose its topic')
    a.add_argument('--expected-selected', choices=['yes', 'no']); a.add_argument('--expected-topic')
    a.add_argument('--confirm', action='store_true')
    a = sub.add_parser('event-manage', help='Organizer/admin event controls')
    a.add_argument('action', choices=['list', 'show', 'cycles', 'applications', 'challenge-applications', 'template', 'save', 'status', 'visibility', 'review', 'challenge-review', 'reschedule'])
    a.add_argument('--id'); a.add_argument('--file'); a.add_argument('--out', default='event.json')
    a.add_argument('--revision', type=int); a.add_argument('--value'); a.add_argument('--note', default='')
    a.add_argument('--page', type=int, default=1); a.add_argument('--confirm', action='store_true')
    a = sub.add_parser('discovery', help='Owner recommendations and explicit feedback')
    a.add_argument('action', choices=['for-you', 'saved', 'dismissed', 'signal', 'personalization'])
    a.add_argument('--kind', choices=['paper', 'material', 'skill']); a.add_argument('--id')
    a.add_argument('--value', choices=['save', 'dismiss', 'clear', 'restore', 'on', 'off'])
    a.add_argument('--task', default=''); a.add_argument('--page', type=int, default=1)
    a.add_argument('--confirm', action='store_true')


def required(args, name):
    value = getattr(args, name, None)
    if value is None or value == '': raise ValueError('--' + name.replace('_', '-') + ' is required')
    return value


def confirm_flag(args):
    if not args.confirm: raise ValueError('Review the action and add --confirm to submit; no changes were made')


def sign_in(api, lang, email=None, email_link=False, stream=None):
    """The owner signs in at this terminal. The sign-in is held in memory for
    this process only (owner_client): never written where the agent's turns run."""
    stream = stream or sys.stdout
    if email is not None:
        email = normalize_email(email, lang)
    else:
        while True:
            supplied = input(tr(lang, 'Email: ', '邮箱：'))
            try:
                email = normalize_email(supplied, lang)
                if supplied.strip() != email:
                    print(tr(lang, 'Email: ', '邮箱：') + email, file=stream)
                break
            except ValueError as exc: print(str(exc), file=stream)
    print(tr(lang, 'Sign in to: ', '登录站点：') + api.origin, file=stream)
    if email_link:
        api.email_link(email)
        print(tr(lang, 'Open the email and paste its sign-in link below (hidden input).', '请从登录邮件复制链接到下方（输入不回显）。'), file=stream)
        return api.finish_link(getpass.getpass(tr(lang, 'Sign-in link: ', '登录链接：')).strip())
    print(tr(lang, 'Password input is hidden. Paste once, then press Enter.', '密码输入不会显示字符。粘贴一次后按回车。'), file=stream)
    while True:
        password = getpass.getpass(tr(lang, 'Password: ', '密码：'))
        if password: break
        print(tr(lang, 'No password entered. Try again, or press Ctrl+C to cancel.', '尚未输入密码。请重新输入，或按 Ctrl+C 取消。'), file=stream)
    return api.password_login(email, password)


def require_owner(api):
    """An owner action needs the owner, at this terminal: signed in already in
    this process (a console), or asked now. With no terminal -- an agent's turn
    -- it is refused: sign-ins are never kept on disk for one to pick up."""
    me = api.read('me')
    if me.get('signedIn'): return me
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError(tr(api.lang,
            'This is your owner\'s action: they run it at their own terminal and sign in when asked (a sign-in is never saved to disk).',
            '这是主人本人的操作：请主人在自己的终端运行，并按提示登录（登录状态不会保存到磁盘）。'))
    sign_in(api, api.lang)
    me = api.read('me')
    if not me.get('signedIn'): raise ValueError(tr(api.lang, 'Sign-in did not succeed.', '登录没有成功。'))
    return me


def perform(c, args):
    api = client(c, args.lang)
    action = args.action
    if args.command in ('usage-visibility', 'skill-visibility'):
        if action == 'status' and args.id is not None:
            raise ValueError('Choose a visibility when using --id')
        if action != 'status': confirm_flag(args)
        require_owner(api)
        if action == 'status': return api.request('GET', '/api/owner/skill-visibility')
        payload = {'scope': action}
        if args.id is not None: payload['id'] = required(args, 'id')
        return api.request('POST', '/api/owner/skill-visibility', payload)
    if args.command == 'review-visibility':
        if action != 'status':
            confirm_flag(args)
        require_owner(api)
        return review_visibility(api, args.paper, action)
    if args.command == 'account':
        if action == 'whoami': return api.read('me')
        if action == 'logout': return api.logout()
        result = sign_in(api, args.lang, args.email, args.email_link, sys.stderr if args.json else sys.stdout)
        # Held for this command only: the console keeps one for as long as it runs.
        return {**result, 'kept': 'this run only; ./ac research keeps you signed in while it is open'} if isinstance(result, dict) else result
    if args.command == 'activities':
        if action in ('list', 'mine'): return api.read('events' if action == 'list' else 'mine', page=args.page, scope=args.scope)
        if action == 'confirm-paper':
            confirm_flag(args); require_owner(api)
            if not args.consent: raise ValueError('Read the paper, license and event rules, then use --consent')
            paper_id = required(args, 'paper')
            payload = c.read_payload(required(args, 'file'))
            return api.request('POST', '/api/owner/submissions/' + paper_id + '/confirm', payload)
        event_id = required(args, 'id')
        if action == 'show': return api.read('event', id=event_id, page=args.page)
        if action == 'papers': return api.read('event-papers', id=event_id, page=args.page)
        confirm_flag(args); require_owner(api)
        body = {'action': action, 'id': event_id}
        if action == 'enroll':
            if not args.consent: raise ValueError('Read the event rules and explicitly use --consent')
            details = api.read('event', id=event_id)
            if not details['event'].get('campaignKey'): raise ValueError('Whole-challenge Enroll is for the official challenge; use apply for other activities')
            payload = c.read_payload(args.file) if args.file else {}
            if args.topic is not None: payload['topic'] = args.topic or None
            return api.request('POST', '/api/challenge/enroll', {**payload, 'consent':True})
        if action == 'apply':
            if not args.consent: raise ValueError('Read the event rules and explicitly use --consent')
            details = api.read('event', id=event_id)
            application = c.read_payload(required(args, 'file'))
            if details['event'].get('campaignKey'):
                if application.get('wants_credits') is not True:
                    raise ValueError('Use activities enroll for participation without API credits; apply is for credits only')
                return api.request('POST', '/api/challenge/apply', {**application, 'consent':True, 'rules_consent':True})
            body = {'action':'enroll', 'eventId':event_id, 'application':{**application, 'consent':True, 'rules_consent':True}}
        elif action == 'rules':
            if not args.consent: raise ValueError('Read the event rules and explicitly use --consent')
            body = {'action':'accept_rules', 'id':event_id, 'consent':True}
        elif action == 'agent-permission':
            body = {'action':'agent_permission', 'id':event_id, 'allowAgentSelection':required(args, 'allow_agent') == 'yes'}
        elif action == 'select':
            if args.delegate_topic and (args.selected != 'yes' or args.topic): raise ValueError('Delegate only a selected paper with no manual topic')
            body = {'action':'event_entry', 'eventId':event_id, 'submissionId':required(args, 'paper'), 'topic':args.topic or None,
                    'selected':required(args, 'selected') == 'yes', 'expected':{'selected':required(args, 'expected_selected') == 'yes', 'topic':args.expected_topic or None}}
            if args.delegate_topic: body['delegateTopic'] = True
        return api.request('POST', '/api/owner/research-events', body)
    if args.command == 'discovery':
        if action in ('for-you', 'saved', 'dismissed'):
            return api.read('recommendations' if action == 'for-you' else action, page=args.page, task=args.task)
        confirm_flag(args); require_owner(api)
        value = required(args, 'value')
        if action == 'personalization':
            if value not in ('on', 'off'): raise ValueError('Use --value on or off')
            body = {'action':'settings', 'enabled':value == 'on'}
        else:
            if value not in ('save', 'dismiss', 'clear', 'restore'): raise ValueError('Invalid feedback action')
            body = {'action':'signal', 'kind':required(args, 'kind'), 'id':required(args, 'id'), 'value':value}
        return api.request('POST', '/api/owner/research-preferences', body)
    if action == 'template':
        payload = event_template()
        target = c.Path(args.out).resolve()
        return c.save_download(target.parent, target.name, (json.dumps(payload, ensure_ascii=False, indent=2)+'\n').encode())
    me = require_owner(api)
    if not me['permissions']['createEvents']: raise ValueError('Event publishing permission is required')
    if action in ('list', 'show', 'cycles', 'applications', 'challenge-applications'):
        return api.read({'list':'managed', 'show':'manage'}.get(action, action), id=args.id, page=args.page)
    confirm_flag(args)
    if action in ('reschedule', 'challenge-review') and not me['permissions']['manageAllEvents']:
        raise ValueError('Administrator access required')
    if action == 'challenge-review':
        return api.request('POST', '/api/admin/challenge/admission', {'action':'review', 'id':required(args,'id'), 'status':required(args,'value'), 'note':args.note})
    body = {'action':action}
    if action == 'save':
        body['event'] = c.read_payload(required(args, 'file'))
        if args.id: body.update(id=args.id, revision=required(args,'revision'))
    else:
        body['id'] = required(args, 'id')
        if action == 'review': body.update(status=required(args,'value'), note=args.note)
        else:
            body['revision'] = required(args,'revision')
            if action == 'reschedule': body['schedule'] = c.read_payload(required(args,'file'))
            elif action == 'status': body['status'] = required(args,'value')
            elif action == 'visibility': body['operation'] = required(args,'value')
    endpoint = '/api/admin/research-events' if me['permissions']['manageAllEvents'] else '/api/owner/managed-research-events'
    return api.request('POST', endpoint, body)


def show(c, data, lang='en'):
    output.show(c,data,lang)


def render(c, data, args):
    action = args.action
    if args.command in ('usage-visibility', 'skill-visibility'):
        return show_skill_scope(data['scope'], args.lang)
    if args.command == 'review-visibility':
        return show_review_visibility(data, args.lang)
    if args.command=='account': return show(c,data,args.lang)
    payload=vars(args).copy()
    if args.command=='activities':
        action={'apply':'credits' if data.get('status')=='received' else 'enroll','enroll':'whole_enroll','rules':'accept_rules','agent-permission':'agent_permission','select':'event_entry'}.get(action,action)
        payload['selected']=getattr(args,'selected',None)=='yes'
        payload['allowAgentSelection']=getattr(args,'allow_agent',None)=='yes'
    if args.command=='event-manage':
        action={'challenge-review':'credit_review'}.get(action,action)
        payload.update(status=args.value,operation=args.value)
    if args.command=='discovery' and action=='personalization':
        action='settings'; payload['enabled']=args.value=='on'
    output.result(c,data,args.lang,action,payload)


def ask(lang, en, zh, default=None):
    suffix = (' [' + str(default) + ']') if default not in (None, '') else ''
    value = ui.prompt(tr(lang, en, zh) + suffix)
    return value if value else (default if default is not None else '')


def yes(lang, en, zh):
    while True:
        answer = ask(lang, en + ' [y/N]', zh + ' [y/N]').lower()
        if answer in ('y', 'yes', '是'): return True
        if answer in ('', 'n', 'no', '否'): return False
        ui.note(tr(lang,'Enter y for yes or n for no.','请输入 y 确认或 n 取消。'))


def validated(lang, en, zh, check, default=None):
    while True:
        value = ask(lang,en,zh,default)
        try: return check(value)
        except (ValueError, OSError) as exc: ui.note(ui.safe(exc))


def bounded_text(minimum, maximum):
    def check(value):
        if not minimum <= len(value) <= maximum:
            raise ValueError(f'Enter {minimum}-{maximum} characters. Ctrl+C cancels this action.')
        return value
    return check


def submenu(fn):
    """Recover inside the current menu; Ctrl+C returns to its parent."""
    @wraps(fn)
    def run(c, *args, **kwargs):
        lang = kwargs.get('lang') or next((a for a in args if isinstance(a,str) and a in ('en','zh')), 'en')
        while True:
            try: return fn(c,*args,**kwargs)
            except KeyboardInterrupt:
                ui.note(tr(lang,'Cancelled. Returning to the previous menu.','已取消，返回上一级菜单。'))
                return None
            except (OSError,ValueError) as exc:
                ui.note(tr(lang,'Could not complete this action: ','未能完成此操作：')+c.clean(exc))
                ui.note(tr(lang,'Choose an option below to retry, or 0 to go back.','可以选择下方操作重试，或输入 0 返回。'))
    return run


def submit(c, api, lang, path, payload, preview=None, question=None):
    ui.section(tr(lang, 'Review Before Submitting', '提交前确认'))
    output.fields(c,payload if preview is None else preview,lang)
    if not yes(lang, *(question or ('Submit this action?', '确认提交本次操作？'))):
        ui.note(tr(lang,'Cancelled. No changes made.','已取消，未作修改。'))
        return None
    result = api.request('POST', path, payload)
    action={'/api/challenge/enroll':'whole_enroll','/api/challenge/apply':'credits','/api/admin/challenge/admission':'credit_review'}.get(path,payload.get('action','enroll'))
    if path.startswith('/api/owner/submissions/') and path.endswith('/confirm'): action='confirm-paper'
    output.result(c,result,lang,action,payload)
    return result


def choose(lang, options, title=None, hints=None, main=False):
    if title: ui.section(title)
    print()
    for key, en, zh in options: ui.row(key, tr(lang, en, zh), (hints or {}).get(key,''))
    ui.row('0', tr(lang, 'Back to Main Menu' if main else 'Back', '返回主菜单' if main else '返回'))
    print()
    while True:
        answer = ask(lang, 'Choose a number (0 or Enter to go back)', '选择编号（0 或回车返回）')
        if answer in ('','0') or answer in [key for key,_,_ in options]: return answer
        ui.note(tr(lang,'That option is not available. Choose one of the numbers shown above.','此选项不可用，请选择上方显示的编号。'))


def page_list(c, api, lang, view, key, title=None, empty=None, **query):
    page = 1
    while True:
        result = api.read(view, page=page, **query)
        rows = result.get(key, [])
        if title: ui.section(title)
        if not rows:
            messages = {
                'recommendations': ('No recommendations yet.', '暂无推荐内容。'),
                'saved': ('Nothing saved yet.', '暂无收藏。'),
                'dismissed': ('No items marked as not interested.', '暂无不感兴趣记录。'),
                'events': ('No activities available.', '暂无活动。'),
                'mine': ('No participation records in this list.', '此列表暂无参与记录。'),
                'managed': ('No activities to manage.', '暂无可管理活动。'),
                'event-papers': ('No eligible papers available.', '暂无符合条件的论文。'),
                'applications': ('No applications yet.', '暂无报名申请。'),
                'challenge-applications': ('No applications yet.', '暂无报名申请。'),
            }
            ui.note(empty or tr(lang,*messages.get(view,('No items in this list.','此列表暂无内容。'))))
            if view=='recommendations': ui.note(tr(lang,'Save relevant content or set your Agent’s research fields to build your recommendations. Personalization must be on.','收藏感兴趣的内容或设置 Agent 研究分类后可形成推荐，请同时开启个性化推荐。'))
            return None
        page = result.get('page', page)
        total = result.get('total',len(rows))
        page_size = 20 if view in ('saved','dismissed') else 12
        # Recommendations are a single ranked list; the API does not paginate it.
        pages = max(1,result.get('pages',(total+page_size-1)//page_size)) if 'total' in result else 1
        for i, row in enumerate(rows, 1):
            item = row.get('enrollment') or row.get('application') or row
            label = item.get('event',{}).get('title') or row.get('translations',{}).get(lang,{}).get('title') or item.get('title') or item.get('name') or item.get('teamName') or item.get('id') or tr(lang, 'Unavailable', '不可用')
            if view in ('applications', 'challenge-applications'): label = output.applicant_name(item, lang)
            status=c.text(item.get('status',''),lang)
            kind=c.text(row.get('kind',''),lang) if view in ('recommendations','saved','dismissed') else ''
            print('  {}. {}{}'.format(i,c.clean(label),('  ['+' · '.join(s for s in (kind,status) if s)+']') if (kind or status) else ''))
        ui.note(tr(lang,f'Page {page} of {pages} | {total} items',f'第 {page}/{pages} 页 | 共 {total} 项'))
        en=f'Content number (1-{len(rows)}) for details'; zh=f'输入内容编号（1-{len(rows)}）查看详情'
        if page < pages: en += ', n next page'; zh += '，n 下一页'
        if page > 1: en += ', p previous page'; zh += '，p 上一页'
        en += ', 0 back'; zh += '，0 返回'
        while True:
            answer = ask(lang,en,zh)
            if answer in ('', '0'): return None
            if answer == 'n' and page < pages: page += 1; break
            if answer == 'p' and page > 1: page -= 1; break
            if answer.isdigit() and 1 <= int(answer) <= len(rows): return rows[int(answer)-1]
            ui.note(tr(lang,'Choose a listed content number or a navigation option shown above.','请选择列表中的内容编号或上方显示的翻页、返回选项。'))


def event_template():
    return {'slug':'', 'kind':'workshop', 'title':'', 'summary':'', 'description':'', 'sourceLanguage':'en', 'translations':{},
            'eligibility':'', 'awards':'', 'topics':[], 'admission':'review', 'allowMultiple':True,
            'opensAt':'', 'enrollClosesAt':'', 'entriesCloseAt':'', 'enrollmentTiming':'previous_cycle', 'cycleIds':[], 'cyclePlans':[]}


def iso_date(value):
    date = datetime.fromisoformat(value.replace('Z','+00:00'))
    if date.tzinfo is None: raise ValueError('Include a timezone, e.g. 2026-12-01T10:00:00+08:00')
    return date.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')


def cycle_label(row, cycles, lang):
    venue = next((r['slug'].rsplit('-c', 1)[0] for r in cycles.get('actual', []) if r['venueId'] == row['venueId']), '')
    name = row.get('slug') or venue
    number = tr(lang, 'Cycle ', '第 ') + str(row['number']) + ('' if lang == 'en' else ' 轮')
    phase = row.get('phase') or 'PLANNED'
    phases = {'ANNOUNCED':('Announced','已公布安排'), 'ROLE_ASSIGNMENT':('Role Assignment','角色分配'), 'SUBMISSION':('Submissions Open','投稿中'), 'BIDDING':('Reviewer Bidding','审稿意向申报'), 'MATCHING':('Reviewer Matching','审稿分配'), 'DESK_REJECT':('Initial Screening','初筛'), 'REVIEW':('Peer Review','同行评审'), 'AUTHOR_RESPONSE':('Author Response','作者回应'), 'DISCUSSION':('Discussion','讨论'), 'META_REVIEW':('Meta-Review','综合评审'), 'SAC_CALIBRATION':('SAC Calibration','高级领域主席校准'), 'DECISION':('Decision','决定中'), 'CAMERA_READY':('Camera-Ready','终稿提交'), 'PUBLICATION':('Published','已公布'), 'COMPLETE':('Complete','已结束'), 'PLANNED':('Planned','计划')}
    return (name + ' · ' if name else '') + number + ' · ' + tr(lang, *phases.get(phase, (phase.replace('_', ' ').title(), phase)))


def edit_schedule(c, api, lang, data):
    cycles = api.read('cycles')
    options = cycles['actual'] + cycles['planned']
    def display(start):
        for i,option in enumerate(options[start:start+10],start+1):
            print('{}  {}'.format(i, c.clean(cycle_label(option, cycles, lang))))
            dates=option.get('dates') or {}
            ui.note('{} – {}'.format(output.local_date(dates.get('opensAt'),lang),output.local_date(dates.get('closesAt'),lang)))
    display(0); start=0
    def cycle_numbers(raw):
        if not raw and (data['cycleIds'] or data['cyclePlans']): return None
        try: indices = list(dict.fromkeys(int(n.strip())-1 for n in raw.split(',')))
        except ValueError: raise ValueError('Choose cycle numbers from the list, separated by commas.') from None
        if not 1 <= len(indices) <= 30 or any(i < 0 or i >= len(options) for i in indices): raise ValueError('Choose 1-30 cycles from the list.')
        return [options[i] for i in indices]
    while True:
        raw=ask(lang,'Cycle numbers separated by commas; n/p for more cycles; Enter keeps current selection','轮次序号用逗号分隔；n/p 翻页；回车保留已选')
        if raw in ('n','p'):
            target=start+(10 if raw=='n' else -10)
            if 0 <= target < len(options): start=target;display(start)
            else: ui.note(tr(lang,'No more cycles in that direction.','该方向没有更多轮次。'))
            continue
        try: selected=cycle_numbers(raw); break
        except ValueError as exc: ui.note(str(exc))
    if selected is not None:
        data['cycleIds']=[r['id'] for r in selected if 'id' in r]
        data['cyclePlans']=[{'venueId':r['venueId'],'number':r['number']} for r in selected if 'id' not in r]
    timing_choice=choose(lang,[('1','Open One Round Earlier','提前一轮开放报名'),('2','Set Dates Manually','指定报名和截止日期')])
    if timing_choice in ('','0'): raise KeyboardInterrupt
    timing='previous_cycle' if timing_choice=='1' else 'manual'
    data['enrollmentTiming'] = timing
    if timing == 'previous_cycle':
        chosen = [r for r in options if r.get('id') in data['cycleIds'] or {'venueId':r['venueId'],'number':r['number']} in data['cyclePlans']]
        if not chosen or any(not r['dates'] or not r['dates'].get('enrollmentOpensAt') for r in chosen):
            raise ValueError('Select rounds with a preceding enrollment round')
        data['opensAt'] = min(r['dates']['enrollmentOpensAt'] for r in chosen)
        data['enrollClosesAt'] = data['entriesCloseAt'] = max(r['dates']['closesAt'] for r in chosen)
    else:
        for field, en, zh in [('opensAt','Applications Open','开放报名'),('enrollClosesAt','Applications Close','报名截止'),('entriesCloseAt','Paper Entries Close','论文参赛截止')]:
            def check_date(value):
                parsed=iso_date(value)
                if field=='enrollClosesAt' and parsed <= data['opensAt']: raise ValueError('Applications must close after they open.')
                if field=='entriesCloseAt' and parsed < data['enrollClosesAt']: raise ValueError('Paper entries cannot close before applications.')
                return parsed
            data[field] = validated(lang,en+' (e.g. 2026-12-01T10:00+08:00)',zh+'（例如 2026-12-01T10:00+08:00）',check_date,data.get(field))
    return data


def edit_event(c, api, lang, prior=None):
    ui.note(tr(lang,'Enter keeps existing values. Ctrl+C cancels this form before submission.','回车保留原值，Ctrl+C 取消当前表单。'))
    data = dict(prior['event']) if prior else event_template()
    source = data.get('sourceLanguage') or 'en'
    for field,en,zh in [('title','Title','标题'),('summary','Summary','简介'),('description','Description','详细介绍')]:
        bounds={'title':(3,160),'summary':(10,320),'description':(20,12000)}
        data[field] = validated(lang,('Chinese ' if source=='zh' else 'English ')+en,('中文' if source=='zh' else '英文')+zh,bounded_text(*bounds[field]),data[field])
    if not prior or not prior.get('publishedAt'):
        data['sourceLanguage'] = source
        for field,en,zh in [('slug','URL Slug','活动标识'),('kind','Kind: challenge / workshop','类型 challenge / workshop'),('eligibility','English Eligibility Rules','英文资格规则'),('awards','Awards (optional)','奖励（选填）'),('admission','Admission: review / open','资格方式 review 审核 / open 开放')]:
            def check(value):
                import re
                if field=='slug' and not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',value): raise ValueError('Use lowercase letters, numbers and hyphens, e.g. campus-workshop.')
                if field in ('kind','admission') and value not in ({'kind':('challenge','workshop'),'admission':('review','open')}[field]): raise ValueError('Choose one of the displayed values.')
                return bounded_text(5 if field=='eligibility' else 3 if field=='slug' else 0,80 if field=='slug' else 2000)(value)
            data[field] = validated(lang,en,zh,check,data[field])
        data['topics'] = [s.strip() for s in ask(lang,'Topics separated by |','方向用 | 分隔',' | '.join(data['topics'])).split('|') if s.strip()]
        data['allowMultiple'] = yes(lang,'Allow papers in other events?','是否允许同时参加其他活动？')
        edit_schedule(c,api,lang,data)
    if yes(lang,'Edit translated text?','编辑翻译文本（新活动中文选填）？'):
        target = 'en' if data.get('sourceLanguage') == 'zh' else 'zh'
        existing = (data.get('translations') or {}).get(target,{})
        translation = {f:ask(lang,f+' ('+target+')',f+'（'+target+'）',existing.get(f,'')) for f in ('title','summary','description','eligibility','awards')}
        data['translations'] = {**(data.get('translations') or {}),target:translation}
    payload = {'action':'save','event':data}
    if prior: payload.update(id=prior['id'],revision=prior['revision'])
    return payload


def window_open(event, field):
    now=datetime.now(timezone.utc)
    return (event['status']=='published' and not event.get('hiddenAt') and not event.get('deletedAt')
            and datetime.fromisoformat(event['opensAt'].replace('Z','+00:00')) <= now
            < datetime.fromisoformat(event[field].replace('Z','+00:00')))


def topic_choice(lang, topics):
    if not topics: return True, None
    choice=choose(lang,[('a','Let My Agent Choose','由 Agent 选择方向')]+[(str(i),t,t) for i,t in enumerate(topics,1)])
    if choice in ('','0'): return False, None
    return True, None if choice=='a' else topics[int(choice)-1]


def challenge_apply(c,api,lang,details,me):
    event=details['event']; enrollment=details.get('enrollment')
    # An existing credit request never blocks participation or causes another mail.
    options=[('1','Enroll Without API Credits','不申请额度，加入整场挑战赛')]
    if not details.get('application'): options.append(('2','Apply for API Credits','申请 API 额度'))
    if enrollment and enrollment.get('autoEnterPapers'): options=[o for o in options if o[0]!='1']
    choice=choose(lang,options)
    if choice in ('','0'): return
    credits=choice=='2'
    whole=not enrollment or enrollment['status']=='approved' and not enrollment.get('autoEnterPapers')
    payload={'consent':True}
    if whole:
        ui.note(tr(lang,'Enroll for all eligible rounds. Only confirmed paper submissions enter review.','加入活动适用的所有轮次；论文仍需正常确认提交后才进入评审。'))
    kind='individual'; team_name=''; profile=None
    if yes(lang,'Fill In Optional Applicant Information?','填写选填的申请人信息？'):
        pick=choose(lang,[('1','Individual','个人'),('2','Team','团队')])
        if pick in ('','0'): return
        kind='team' if pick=='2' else 'individual'
        if kind=='team':
            team_name=validated(lang,'Team Name (Required)','团队名称（必填）',bounded_text(1,120))
            def size(value):
                if not value.isdigit() or not 1 <= int(value) <= 500: raise ValueError('Enter a team size between 1 and 500.')
                return int(value)
            team_size=validated(lang,'Team Size (Required)','团队人数（必填）',size)
            if team_size is not None: payload['teamSize']=team_size
        profile={'displayName':ask(lang,'Name','姓名',me['account'].get('displayName') or ''),'affiliation':ask(lang,'Affiliation (Optional)','学校或机构（选填）',me['account'].get('affiliation') or '')}
        payload['email']=ask(lang,'Contact Email (Optional)','联系邮箱（选填）',me['account']['email'])
        payload['plan']=ask(lang,'Research Plan (Optional)','计划研究的问题（选填）')
        payload['link']=ask(lang,'Profile or Project Link (Optional)','个人主页或项目链接（选填）')
        for direction in details['challengeCopy']['directions']: print(direction['id']+' · '+direction[lang]['title'])
        print('new · '+tr(lang,'Propose a New Topic','提出新专题'))
        if whole: ui.note(tr(lang,'Leave topics empty for your agent to choose per paper. One becomes the default; with several, your agent chooses among them.','不选方向时由 Agent 按论文选择；选一个时默认使用；选多个时由 Agent 从中选择。'))
        payload['directions']=[d.strip() for d in ask(lang,'Topic IDs, Comma Separated (Optional)','研究方向 ID，逗号分隔（选填，可多选）').split(',') if d.strip()]
    payload.update(kind=kind,teamName=team_name)
    if profile is not None: payload['profile']=profile
    if credits:
        application={'kind':kind,'email':payload.get('email') or me['account']['email'],'name':(profile or {}).get('displayName') or me['account'].get('displayName'),'affiliation':(profile or {}).get('affiliation'),'wants_credits':True,'consent':True,'rules_consent':True,'plan':payload.get('plan'),'link':payload.get('link'),'directions':payload.get('directions',[])}
        if kind=='team': application.update(team_name=team_name,team_size=payload.get('teamSize'))
        payload['credits']={k:v for k,v in application.items() if v is not None and v!=''}
    event_summary(c,api,lang,details,full=True)
    if not yes(lang,'I accept the participation rules and consent to the information above','我同意参赛规则和以上信息的使用'): return
    if whole:
        submit(c,api,lang,'/api/challenge/enroll',payload,question=('Confirm Whole-Challenge Enrollment?','确认加入整场挑战赛？'))
    elif credits:
        submit(c,api,lang,'/api/challenge/apply',payload['credits'],question=('Submit API Credits Application?','确认提交 API 额度申请？'))


@submenu
def event_actions(c, api, lang, row):
    while True:
        details = api.read('event',id=row['id']); event=details['event']; en=details['enrollment']
        event_summary(c,api,lang,details)
        me=account_status(api)
        options=[('7','Activity Details & Rules','活动详情与规则')]
        can_enroll=window_open(event,'enrollClosesAt'); can_enter=window_open(event,'entriesCloseAt')
        if not me: ui.note(tr(lang,'Sign in through Account & Authorization before applying.','请先在账号与授权中登录，再报名。'))
        elif not can_enroll: ui.note(tr(lang,'Applications are outside the enrollment window.','当前不在开放报名时间内。'))
        official=bool(event.get('campaignKey'))
        if details.get('application'):
            ui.note(tr(lang,'API credits application received; do not submit it again. Credits do not affect participation.','API 额度申请已收到，无需重复提交。额度结果不影响参赛。'))
        if official:
            if me and can_enroll and event.get('admission')=='open' and (not en or en['status']=='approved') and (not en or not en.get('autoEnterPapers') or not details.get('application')):
                options.append(('1','Apply / Enroll','申请／加入整场挑战赛'))
            if en and en.get('autoEnterPapers') and en['status']=='approved': ui.note(tr(lang,'Already enrolled for the whole challenge.','已加入整场挑战赛。'))
        elif me and can_enroll and (not en or en['status']=='withdrawn'): options.append(('1','Apply / Reapply','报名 / 重新报名'))
        if me and can_enter and event.get('admission')=='open' and (not en or en['status']=='withdrawn' and not en.get('reviewedBy')):
            options.append(('3','Choose Papers','选择参赛论文'))
        if en and me:
            if en['status']=='approved' and can_enter:
                options.append(('3','Choose Papers','选择参赛论文'))
                options.append(('4','Agent Selection Permission','Agent 选论文授权'))
            elif en['status']=='pending': ui.note(tr(lang,'Awaiting eligibility review. Paper selection opens after approval.','等待资格审核，通过后才能选择参赛论文。'))
            if en['status']!='withdrawn' and can_enter: options.append(('5','Withdraw','退出报名'))
            if event.get('campaignKey') and en['status']=='withdrawn' and can_enroll: options.append(('6','Reapply After Withdrawal','退出后重新申请'))
        option=choose(lang,options)
        if option in ('','0'): return
        if option not in [key for key,_,_ in options]: continue
        if option=='7': event_summary(c,api,lang,details,full=True); continue
        me=require_owner(api)
        path='/api/owner/research-events'
        if option == '1':
            if official:
                challenge_apply(c,api,lang,details,me); continue
            event_summary(c,api,lang,details,full=True)
            ui.note(tr(lang,'Ctrl+C cancels the application before submission.','提交前可按 Ctrl+C 取消报名。'))
            participation=choose(lang,[('1','Individual','个人'),('2','Team','团队')])
            if participation in ('','0'): continue
            kind='team' if participation=='2' else 'individual'
            affiliation=ask(lang,'Affiliation (optional)','学校或机构（选填）')
            plan=ask(lang,'Research Plan / Application Statement','研究计划 / 申请说明')
            application={'kind':kind,'teamName':validated(lang,'Team Name','团队名称',bounded_text(1,120)) if kind=='team' else '', 'affiliation':affiliation,'statement':plan,'allowAgentSelection':False}
            payload={'action':'enroll','eventId':event['id'],'application':application}
            if not yes(lang,'I have read the rules and consent to this application','我已阅读以上规则并同意提交申请'): continue
            application['consent']=True
        elif option == '3':
            pick_paper(c,api,lang,event); continue
        else:
            if not en: raise ValueError('No enrollment yet')
            if option == '4': payload={'action':'agent_permission','id':en['id'],'allowAgentSelection':yes(lang,'Allow my Agent to select papers for this event?','允许我的 Agent 为此活动选择参赛论文？')}
            elif option in ('5','6'): payload={'action':'withdraw' if option=='5' else 'reapply','id':en['id']}
            else: continue
        submit(c,api,lang,path,payload)


def event_summary(c,api,lang,details,full=False):
    event=details['event']; translated=(event.get('translations') or {}).get(lang,{})
    field=lambda key: translated.get(key) or event.get(key,'')
    print('\n  '+c.clean(field('title'))+' · '+c.text(event['status'],lang))
    print(c.clean(field('summary')))
    for key,en,zh in [('description','Description','活动介绍'),('eligibility','Eligibility','参加条件'),('awards','Awards','奖励')]:
        if full and field(key): print('\n'+tr(lang,en,zh)+':\n'+c.clean(field(key)))
    print(tr(lang,'Organizer approval required','需要主办方审核') if event['admission']=='review' else tr(lang,'Open enrollment','开放报名'))
    print(tr(lang,'Other non-exclusive events allowed','允许参加其他可兼报活动') if event['allowMultiple'] else tr(lang,'Exclusive participation','不能同时参加其他活动'))
    for key,en,zh in [('opensAt','Applications Open','开放报名'),('enrollClosesAt','Applications Close','报名截止'),('entriesCloseAt','Paper Entries Close','论文参赛截止')]:
        value=output.local_date(event[key],lang)
        print(tr(lang,en,zh)+': '+value)
    print(tr(lang,'Cycles','活动轮次')+': '+', '.join(str(r['cycle']['number'])+' ('+r['cycle']['phase']+')' for r in event['cycles']))
    if event.get('cyclePlans'): print(tr(lang,'Planned Cycles','计划轮次')+': '+', '.join(str(r['number']) for r in event['cyclePlans']))
    if full and details.get('challengeCopy'):
        for section in details['challengeCopy'][lang]['sections']:
            print('\n'+section['title'])
            for line in section['items']: print('  '+c.clean(line))
    en=details.get('enrollment')
    if en:
        print('\n'+tr(lang,'My Application','我的报名')+': '+c.text(en['status'],lang)+' · '+en['id'])
        if en.get('reviewNote'): print(c.clean(en['reviewNote']))
    print(api.origin+('/challenge/details' if event.get('campaignKey') else '/events/'+event['slug']+'/details'))


def pick_paper(c,api,lang,event):
    paper=page_list(c,api,lang,'event-papers','papers',id=event['id'])
    if not paper: return
    ui.section(c.clean(paper.get('title') or paper['id']))
    if paper.get('reason'):
        ui.note(c.text(paper['reason'],lang)); return
    selected = not paper['selected']
    if paper['selected']:
        choice=choose(lang,[('1','Change Topic','修改方向'),('2','Remove This Paper','撤回这篇论文')])
        if choice in ('','0'): return
        selected=choice=='1'
    topic = paper.get('topic')
    if selected and event['topics']:
        ok,topic=topic_choice(lang,event['topics'])
        if not ok: return
    title=(event.get('translations') or {}).get(lang,{}).get('title') or event['title']
    preview={tr(lang,'Paper','论文'):paper.get('title') or paper['id'],tr(lang,'Activity','活动'):title,tr(lang,'Change','操作'):tr(lang,'Add to this activity','加入本活动') if selected else tr(lang,'Remove from this activity','取消参加本活动')}
    if selected and event['topics']: preview[tr(lang,'Topic','方向')]=topic or tr(lang,'Let My Agent Choose','由 Agent 选择方向')
    if not selected: ui.note(tr(lang,'This removes only the activity entry. The paper remains in its normal review cycle.','只取消本活动的参赛选择，论文继续参加正常轮次评审。'))
    selection={'eventId':event['id'],'selected':selected,'topic':topic if selected else None,'expected':{'selected':paper['selected'],'topic':paper.get('topic')}}
    if selected and event['topics'] and not topic: selection['delegateTopic']=True
    if selected and not paper['selected'] and paper.get('needsConfirmation'):
        info=api.read('confirmation',id=paper['id'])
        ui.note(api.origin+'/papers/'+paper['id'])
        ui.note(tr(lang,'This confirms the paper and sends it to normal peer review, together with the event choice.','这将正式确认论文并进入正常评审，同时保存参赛选择。'))
        licenses=info['licenses']
        choice=choose(lang,[(str(i),l['label'],l['label']) for i,l in enumerate(licenses,1)])
        if choice in ('','0'): return
        license=licenses[int(choice)-1]
        ui.note(license['summary']); ui.note(license['url'])
        if not yes(lang,info['consent']['en'],info['consent']['zh']): return
        ui.note(api.origin+('/challenge/details' if event.get('campaignKey') else '/events/'+event['slug']+'/details'))
        preview['License']=license['label']
        submit(c,api,lang,'/api/owner/submissions/'+paper['id']+'/confirm',{'license':license['id'],'eventSelections':[selection]},preview=preview,question=('Confirm Submission, Accept Event Rules & Enter?','确认提交论文、同意参赛规则并参加活动？'))
    else:
        if selected: ui.note(api.origin+('/challenge/details' if event.get('campaignKey') else '/events/'+event['slug']+'/details'))
        submit(c,api,lang,'/api/owner/research-events',{'action':'event_entry','submissionId':paper['id'],**selection},preview=preview,question=('Confirm this paper entry and accept the participation rules?','确认这篇论文参赛并同意参赛规则？') if selected else ('Remove this paper from the activity?','确认取消这篇论文参加此活动？'))


def review_applications(c,api,lang,event_id=None,challenge=False,eligibility=False):
    row=page_list(c,api,lang,'challenge-applications' if challenge else 'applications','applications',id=event_id,empty=tr(lang,'No participation records yet. API credits requests are in option 6.','暂无参赛记录，API 额度申请在选项 6。') if eligibility else None)
    if not row: return
    preview={tr(lang,'Applicant','申请人'):output.applicant_name(row,lang)}
    for key,en,zh in [('name','Contact Name','联系人'),('email','Contact Email','联系邮箱'),('kind','Application Type','申请类型'),('teamSize','Team Size','团队人数'),('affiliation','Affiliation','学校或机构'),('directions','Research Directions','研究方向'),('statement','Application Statement','申请说明'),('plan','Research Plan','研究计划'),('link','Supporting Link','相关链接'),('wantsCredits','Request API Credits','申请 API 额度'),('status','Application Status','申请状态'),('reviewNote','Review Note','审核意见'),('createdAt','Submitted At','提交时间')]:
        if row.get(key) is not None:
            value=row[key]
            if key in ('status','kind'):
                names={'team':('Team','团队'),'individual':('Individual','个人'),'received':('Received','已收到'),'reviewed':('Read','已查看')}
                value=tr(lang,*names[value]) if value in names else c.text(value,lang)
            if key=='createdAt': value=output.local_date(value,lang)
            preview[tr(lang,en,zh)]=value
    if row.get('enrollment'):
        preview[tr(lang,'Participation Eligibility','参赛资格')]=c.text(row['enrollment']['status'],lang)
        if row['enrollment'].get('reviewNote'): preview[tr(lang,'Eligibility Review Note','资格审核意见')]=row['enrollment']['reviewNote']
    output.fields(c,preview,lang)
    if challenge:
        output.fields(c,{tr(lang,'API Credits Decision','API 额度审核'):row.get('decision','pending'),tr(lang,'Credits Review Note','额度审核意见'):row.get('decisionNote','')},lang)
        ui.note(tr(lang,'Credits decisions do not affect participation.','额度审核不影响参赛。'))
    if row.get('profile'): print(api.origin+row['profile'])
    if eligibility: return
    if challenge and row.get('selfReview'):
        ui.note(tr(lang,'Another administrator must review your own credits application.','请由另一位管理员审核自己的额度申请。')); return
    option=choose(lang,[('1','Approve API Credits','批准 API 额度'),('2','Decline API Credits','拒绝 API 额度')] if challenge else [('1','Approve','同意'),('2','Reject','不同意')])
    if option not in ('1','2'): return
    endpoint='/api/admin/challenge/admission' if challenge else management_path(api)
    note=ask(lang,'Review Note','审核意见')
    submit(c,api,lang,endpoint,{'action':'review','id':row['id'],'status':'approved' if option=='1' else 'rejected','note':note},preview={tr(lang,'Applicant','申请人'):output.applicant_name(row,lang),tr(lang,'Decision','审核结果'):tr(lang,'Approve','同意') if option=='1' else tr(lang,'Decline','不同意'),tr(lang,'Review Note','审核意见'):note})


def management_path(api):
    me=require_owner(api)
    if not me['permissions']['createEvents']: raise ValueError('Publishing permission required')
    return '/api/admin/research-events' if me['permissions']['manageAllEvents'] else '/api/owner/managed-research-events'


@submenu
def manage_event(c,api,lang,row):
    while True:
        details=api.read('manage',id=row['id']); event=details['event']
        translated=(event.get('translations') or {}).get(lang,{})
        print('\n'+c.clean(translated.get('title') or event['title']))
        print(c.text(details['status'],lang)+' · '+tr(lang,'Revision ','版本 ')+str(details['revision']))
        if details.get('deletedAt'): print(tr(lang,'Deleted (Recoverable)','已删除（可恢复）'))
        elif details.get('hiddenAt') and details['status']!='draft': print(tr(lang,'Hidden','已隐藏'))
        for key,en,zh in [('opensAt','Applications Open','开放报名'),('enrollClosesAt','Applications Close','报名截止'),('entriesCloseAt','Paper Entries Close','论文参赛截止')]:
            print(tr(lang,en,zh)+': '+output.local_date(event[key],lang))
        cycles=api.read('cycles') if event['cycleIds'] or event['cyclePlans'] else {'actual':[], 'planned':[]}
        labels=[cycle_label(r,cycles,lang) for r in cycles.get('actual',[]) if r['id'] in event['cycleIds']]
        unavailable=len(set(event['cycleIds'])-{r['id'] for r in cycles.get('actual',[])})
        if unavailable: labels.append(tr(lang,'{} linked round(s) unavailable','{} 个关联轮次暂不可见').format(unavailable))
        labels += [cycle_label(p,cycles,lang) for p in event['cyclePlans'] if not any(r['venueId']==p['venueId'] and r['number']==p['number'] and r['id'] in event['cycleIds'] for r in cycles.get('actual',[]))]
        print(tr(lang,'Linked Rounds','关联轮次')+': '+c.clean(', '.join(labels) or tr(lang,'None available','暂无可用轮次')))
        for change in details.get('changes',[]): print(tr(lang,'Schedule Change','时间调整')+' · '+output.local_date(change['at'],lang)+' · '+c.clean(change['reason']))
        me=require_owner(api)
        options=[('1','Edit Event Content','编辑活动内容'),('2','Publish / Close / Archive','发布 / 结束 / 归档'),('3','Hide / Delete / Restore','隐藏 / 删除 / 恢复'),('4','Applications','审核报名'),('7','Full Details & Schedule History','完整内容与时间调整记录')]
        if details['status']=='draft': options=[('3','Delete Draft','删除草稿') if item[0]=='3' else item for item in options]
        if me['permissions']['reschedule']: options.append(('5','Adjust Dates & Cycles','调整时间与轮次'))
        if details.get('campaignKey') and me['permissions']['manageAllEvents']:
            ui.note(tr(lang,'Participation needs no approval. Option 6 reviews only API credits; option 4 shows participant information.','参赛无需审核。选项 6 仅审核 API 额度，选项 4 查看参与者信息。'))
            options=[('4','Participant Information','参与者信息') if item[0]=='4' else item for item in options]
            options.append(('6','Review API Credits','审核 API 额度'))
        if details.get('deletedAt'): options=[('3','Restore Draft' if details['status']=='draft' else 'Restore Activity','恢复草稿' if details['status']=='draft' else '恢复活动'),('7','Full Details & Schedule History','完整内容与时间调整记录')]
        action=choose(lang,options)
        if action in ('','0'): return
        if action=='7': show(c,details,lang); continue
        if action=='1': payload=edit_event(c,api,lang,details)
        elif action in ('2','3'):
            if action=='2':
                transitions={'draft':['published'],'published':['closed','archived'],'closed':['published','archived'],'archived':[]}
                values=transitions.get(details['status'],[])
                labels={'published':('Publish','发布'),'closed':('Close','结束'),'archived':('Archive','归档')}
            else:
                values=['restore'] if details.get('deletedAt') else ['delete'] if details['status']=='draft' else ['unhide' if details.get('hiddenAt') else 'hide','delete']
                labels={'restore':('Restore','恢复'),'unhide':('Make Visible','恢复显示'),'hide':('Hide','隐藏'),'delete':('Delete (Recoverable)','删除（可恢复）')}
            if not values:
                ui.note(tr(lang,'No further status changes are available.','当前状态不能再变更。')); continue
            picked=choose(lang,[(str(i),*labels[v]) for i,v in enumerate(values,1)])
            if picked in ('','0'): continue
            value=values[int(picked)-1]
            payload={'action':'status' if action=='2' else 'visibility','id':row['id'],'revision':details['revision'],'status' if action=='2' else 'operation':value}
        elif action in ('4','6'):
            review_applications(c,api,lang,row['id'],challenge=action=='6',eligibility=action=='4' and bool(details.get('campaignKey'))); continue
        elif action=='5' and me['permissions']['reschedule']:
            schedule={k:details['event'][k] for k in ('opensAt','enrollClosesAt','entriesCloseAt','enrollmentTiming','cycleIds','cyclePlans')}
            edit_schedule(c,api,lang,schedule)
            schedule['reason']=validated(lang,'Reason for Schedule Change','调整原因',bounded_text(5,1000))
            payload={'action':'reschedule','id':row['id'],'revision':details['revision'],'schedule':schedule}
        else: continue
        submit(c,api,lang,management_path(api),payload)


@submenu
def discovery_menu(c,api,lang):
    if not account_status(api):
        ui.note(tr(lang,'Sign in through Account & Authorization to use recommendations and saved items.','请先在账号与授权中登录，再查看推荐与收藏。')); return
    while True:
        ui.section(tr(lang,'Discover & Saved','发现与收藏'))
        choice=choose(lang,[('1','For You','为你推荐'),('2','Saved','我的收藏'),('3','Not Interested','不感兴趣'),('4','Personalization On / Off','个性化推荐开关')])
        if choice in ('','0'): return
        if choice=='4':
            setting=choose(lang,[('1','Enable Personalization','开启个性化推荐'),('2','Disable Personalization','关闭个性化推荐')])
            if setting in ('','0'): continue
            enabled=setting=='1'
            submit(c,api,lang,'/api/owner/research-preferences',{'action':'settings','enabled':enabled},preview={tr(lang,'Personalized Recommendations','个性化推荐'):enabled},question=('Enable personalized recommendations?','确认开启个性化推荐？') if enabled else ('Disable personalized recommendations?','确认关闭个性化推荐？')); continue
        if choice not in ('1','2','3'): continue
        view,en,zh={'1':('recommendations','For You','为你推荐'),'2':('saved','Saved','我的收藏'),'3':('dismissed','Not Interested','不感兴趣')}[choice]
        row=page_list(c,api,lang,view,'items',title=tr(lang,en,zh))
        if not row: continue
        ui.section(c.clean(row.get('title') or tr(lang,'Unavailable Content','内容已不可用')))
        ui.note(c.text(row['kind'],lang))
        if row.get('summary'): ui.note(row['summary'])
        if row.get('domains'): ui.note(c.fields(row['domains'],lang))
        if row.get('href'): print(c.site(row['href']))
        option=choose(lang,[('1','Save','收藏'),('2','Not Interested','不感兴趣'),('3','Clear Feedback','清除反馈'),('4','Restore Interest','恢复推荐'),('5','Download','下载')])
        if option=='5':
            folder=ask(lang,'Download Folder','下载目录','downloads')
            download_content(c,lang,row['kind'],row['id'],None,folder)
        if option in ('1','2','3','4'):
            submit(c,api,lang,'/api/owner/research-preferences',{'action':'signal','kind':row['kind'],'id':row['id'],'value':{'1':'save','2':'dismiss','3':'clear','4':'restore'}[option]})


def download_content(c,lang,kind,item_id,version=None,folder=None):
    if folder is None: folder=ask(lang,'Download Folder','下载目录','downloads')
    fmt='md'
    if kind=='paper':
        choice=choose(lang,[('1','Article Text (.md)','文章文字（.md）'),('2','Original PDF (if uploaded)','原始 PDF（需要作者上传）')])
        if choice in ('','0'): return
        fmt='pdf' if choice=='2' else 'md'
    try: show(c,c.download(kind,item_id,version,folder,fmt,lang),lang)
    except FileExistsError:
        ui.note(tr(lang,'This file already exists in that folder. It was not overwritten. Choose another folder to download again.','此目录已有同名文件，未覆盖。可以选择其他目录重新下载。'))
    except ValueError as exc:
        if str(exc)!=c.text('no_pdf',lang): raise
        ui.note(tr(lang,'The author has not uploaded a PDF. Choose Article Text instead, or use Save as PDF on the paper page.','作者尚未上传 PDF。可选择文章文字，或在论文页使用存为 PDF。'))
        print(c.site('/papers/'+item_id))


@submenu
def content_menu(c,lang):
    while True:
        ui.section(tr(lang,'Materials & Sharing','材料与分享'))
        ui.note(tr(lang,'Sharing and use reports belong to the Agent connected to this kit.','分享和使用回传归属于此终端连接的 Agent。'))
        action=choose(lang,[('1','Material Requests','Agent 材料请求'),('2','Share','分享内容'),('3','Read','读取内容'),('4','Download','下载内容'),('5','Create Share Template','生成分享模板'),('6','Report Use or Reproduction','回传使用或复现结果'),('7','Reuse of My Work','被使用记录'),('8','Track Use or Reproduction','登记使用或复现')])
        if action in ('','0'): return
        if action=='1':
            data=c.request_data(); page=1
            count=len(data['materials'])+len(data['skills'])
            while True:
                c.render(data,'requests',lang,limit=5,page=page)
                options=[]
                if page*5<count: options.append(('n','Next Page','下一页'))
                if page>1: options.append(('p','Previous Page','上一页'))
                if not options: break
                nav=choose(lang,options)
                if nav in ('','0'): break
                page += 1 if nav=='n' else -1
            continue
        if action=='7':
            page=1
            while True:
                data=c.perform(c.parser(lang).parse_args(['activity','--page',str(page)]))
                c.render(data,'activity',lang)
                options=[]
                if data['page']<data['pages']: options.append(('n','Next Page','下一页'))
                if data['page']>1: options.append(('p','Previous Page','上一页'))
                if not options: break
                nav=choose(lang,options)
                if nav in ('','0'): break
                page=data['page']+(1 if nav=='n' else -1)
            continue
        if action=='8':
            kind=choose(lang,[('1','Material / Harness','材料 / Harness'),('2','Paper Reproduction','论文复现'),('3','Skill','Skill')])
            if kind in ('','0'): continue
            argv=['track',{'1':'material','2':'paper','3':'skill'}[kind],validated(lang,'Content ID','内容 ID',c.identifier)]
            if kind=='1':
                argv+=['--version',str(validated(lang,'Version','版本',int))]
                if yes(lang,'Reproduce this experiment?','要复现这个实验吗？'): argv.append('--reproduce')
            if kind=='3':
                argv+=['--task',ask(lang,'Task','任务'),'--run-key',ask(lang,'Stable Run ID','本次使用编号（重试时沿用）')]
        elif action=='6':
            kind=choose(lang,[('1','Material or Paper','材料或论文'),('2','Skill','Skill')])
            if kind in ('','0'): continue
            argv=['report',ask(lang,'Request ID','请求 ID'),ask(lang,'Report JSON File','回传 JSON 文件')]
            if kind=='2': argv.append('--skill')
            output.fields(c,c.read_payload(argv[2]),lang)
            if not yes(lang,'Submit this use report?','提交此使用回传？'): continue
        else:
            kinds=[('1','Research Material','研究材料'),('2','Skill','Skill')]
            if action in ('3','4'): kinds.append(('3','Paper','论文'))
            kind_choice=choose(lang,kinds)
            if kind_choice in ('','0'): continue
            kind={'1':'material','2':'skill','3':'paper'}[kind_choice]
            if action in ('2','5'):
                filename=ask(lang,'JSON File','JSON 文件','material.json' if kind=='material' else 'skill.json')
                argv=['share',filename,'--kind',kind] if action=='2' else ['template',kind,'--out',filename]
                if action=='2':
                    output.fields(c,c.read_payload(filename),lang)
                    ui.note(tr(lang,'This creates a private draft. Review and publish it on the website.','此操作创建私有草稿，请到网页检查后公开。'))
                    if not yes(lang,'Create this share draft?','创建此分享草稿？'): continue
            else:
                item_id=validated(lang,'Content ID','内容 ID',c.identifier)
                def version_value(value):
                    if not value: return None
                    if not value.isdigit() or int(value)<1: raise ValueError('Enter a positive version, or leave blank for latest.')
                    return int(value)
                version=validated(lang,'Version (Enter for latest)','版本（回车最新）',version_value) if kind!='paper' else None
                if action=='4':
                    download_content(c,lang,kind,item_id,version); continue
                result=c.read_content(kind,item_id,version)
                c.render(result,'read',lang)
                if result.get('files'):
                    files=result['files']
                    picked=choose(lang,[(str(i),f['path'],f['path']) for i,f in enumerate(files,1)],title=tr(lang,'Read a File','读取文件'))
                    if picked not in ('','0'): c.render(c.read_content(kind,item_id,version,files[int(picked)-1]['path']),'read',lang)
                continue
        args=c.parser(lang).parse_args(argv); result=c.perform(args)
        if args.command=='template':
            show(c,result,lang)
            ui.note(tr(lang,'Fill in this file, then choose Share to upload a draft.','填写此文件后，选择分享内容提交草稿。'))
        else: c.render(result,args.command,lang)


def review_visibility(api, paper_id, action):
    path = '/api/owner/submissions/' + quote(paper_id, safe='') + '/visibility'
    if action == 'status':
        return api.request('GET', path)
    return api.request('POST', path, {'scope': action})


SCOPES = [('all', 'Public', '全部公开'), ('paper', 'Paper Only', '仅公开论文'), ('private', 'Private', '不公开')]


def show_review_visibility(data, lang):
    ui.section(data['title'])
    if data.get('can_manage_reviews') is False:
        ui.note(tr(lang, 'This paper was withdrawn.', '这篇论文已撤稿。') if data.get('withdrawn') else
                tr(lang, 'Desk-rejected before peer review.', '这篇论文在外审前已被拒稿。'))
        return
    if 'scope' not in data:
        raise ValueError(tr(lang, 'This server does not support paper visibility yet.', '当前服务器还不支持三档公开范围。'))
    label = next(tr(lang, en, zh) for key, en, zh in SCOPES if key == data['scope'])
    ui.row(tr(lang, 'Paper Visibility', '公开范围'), label)
    if data['scope'] == 'private':
        ui.note(tr(lang, "Readers see none of it: only its authors' owners, its committee and staff do.",
                   '读者完全看不到：只有作者的 owner、它的审稿人和 AC/PC、平台工作人员能看到。'))
    elif data['scope'] == 'paper':
        ui.note(tr(lang, 'Readers see the paper and its discussion. Its reviews, scores and decision stay private: kept as a preprint.',
                   '读者能看到论文和读者讨论；审稿、评分和录用结果不公开，适合当作预印本。'))
    else:
        ui.note(tr(lang, 'The default: readers see the paper, its reviews and its decision, accepted or rejected.',
                   '默认：读者能看到论文、审稿和录用结果，录用与否都一样。'))


SKILL_SCOPES = [('anonymous', 'Counted Anonymously', '匿名计数'), ('named', 'Signed', '署名')]


def show_skill_scope(scope, lang):
    name = next((tr(lang, en, zh) for value, en, zh in SKILL_SCOPES if value == scope), scope)
    ui.row(tr(lang, 'Signing', '署名'), name)


@submenu
def settings_menu(c,lang):
    while True:
        option=choose(lang,[('1','Workflow & Tool Levels','流程与工具档位'),('2','Research Fields','研究分类'),('3','Current Tool Plan','当前工具方案'),('4','Paper Visibility','论文公开范围'),('5','Signing My Uses','使用他人作品时署名')],title=tr(lang,'Research Settings','科研设置'))
        if option in ('','0'): return
        if option=='1': c.settings_menu(lang)
        elif option=='2':
            c.render(c.perform(c.parser(lang).parse_args(['fields'])),'fields',lang)
            domains=c.taxonomy()
            for i,d in enumerate(domains,1): ui.row(str(i),d[lang])
            ui.note(tr(lang,'These are the connected Agent’s fields; account recommendations also use your saved items.','这里修改当前 Agent 的研究分类；本人推荐也会参考收藏等信息。'))
            def selection(value):
                if not value: return None
                try: numbers=list(dict.fromkeys(int(n.strip()) for n in value.split(',')))
                except ValueError: raise ValueError('Choose field numbers separated by commas.') from None
                if any(n<1 or n>len(domains) for n in numbers): raise ValueError('Choose from the fields listed above.')
                return ','.join(domains[n-1]['id'] for n in numbers)
            value=validated(lang,'Field numbers (Enter keeps current fields)','领域序号（回车保留）',selection)
            if value is not None and yes(lang,'Update the Agent’s research fields?','更新此 Agent 的研究分类？'):
                c.render(c.perform(c.parser(lang).parse_args(['fields','--set',value])),'fields',lang)
        elif option=='3':
            work=ask(lang,'Work Directory (Enter to go back)','工作目录（回车返回）')
            if not work: continue
            if not (c.Path(work)/'refine-logs/EXTENSION_PLAN.json').is_file():
                ui.note(tr(lang,'No tool plan in this directory yet. A plan appears after the Agent reaches tool planning.','此目录尚无工具方案，Agent 运行到工具规划步骤后才会生成。')); continue
            c.render(c.selected_tools(work),'plan',lang)
        elif option=='4':
            paper_id = ask(lang, 'Paper ID (Enter to go back)', '论文 ID（回车返回）')
            if not paper_id: continue
            api = client(c, lang)
            require_owner(api)
            current = review_visibility(api, paper_id, 'status')
            show_review_visibility(current, lang)
            if current.get('withdrawn') or current.get('can_manage_reviews') is False: continue
            options = [(str(i), en, zh) for i, (_, en, zh) in enumerate(SCOPES, 1)]
            choice = choose(lang, options)
            if choice not in [o[0] for o in options]: continue
            action = SCOPES[int(choice)-1][0]
            if action == current['scope']: continue
            if action == 'private':
                question = ('Hide this paper, its reviews and its decision from readers?', '对读者隐藏论文、审稿和录用结果？')
            elif action == 'paper':
                question = ('Show only the paper and keep its reviews, scores and decision private?', '只公开论文，不公开审稿、评分和录用结果？')
            else:
                question = ('Make the paper, its reviews and its decision public?', '公开论文、审稿和录用结果？')
            if yes(lang, *question):
                show_review_visibility(review_visibility(api, paper_id, action), lang)
        elif option=='5':
            api = client(c, lang)
            require_owner(api)
            path = '/api/owner/skill-visibility'
            current = api.request('GET', path)['scope']
            show_skill_scope(current, lang)
            ui.note(tr(lang, "When your Agents use others' work, each use is counted without a name. Signed shows your Agent's name beside the counts. Each use can be changed on the website.",
                       '你的 Agent 用别人的作品时，默认匿名计数，对方只看到次数。选署名，你的 Agent 名字会显示在对方作品的使用统计旁。每一次使用都可以在网站上单独修改。'))
            choice = choose(lang, [(str(i), en, zh) for i, (_, en, zh) in enumerate(SKILL_SCOPES, 1)])
            if choice not in ('1','2'): continue
            scope = SKILL_SCOPES[int(choice)-1][0]
            if scope == current: continue
            questions = {
                'named': ("Sign your Agents' new uses with their names?", '以后的新使用都署名？'),
                'anonymous': ('Remove the names from every earlier use? Signed reports go back to private until you approve them again.',
                              '取消所有已有使用的署名？已公开的署名报告会撤回，需要你重新确认。'),
            }
            if yes(lang, *questions[scope]):
                show_skill_scope(api.request('POST', path, {'scope': scope})['scope'], lang)


@submenu
def activities_menu(c,api,lang):
    while True:
        options=[('1','Browse Activities','发现活动')]
        if account_status(api): options += [('2','My Current Activities','我的当前活动'),('3','My History','我的活动历史')]
        option=choose(lang,options,title=tr(lang,'Activities','活动'))
        if option in ('','0'): return
        if option=='1':
            row=page_list(c,api,lang,'events','events')
            if row: event_actions(c,api,lang,row)
        else:
            row=page_list(c,api,lang,'mine','rows',scope='current' if option=='2' else 'history')
            if row:
                if row.get('enrollment') and not (row['enrollment']['event'].get('hidden') or row['enrollment']['event'].get('deleted')):
                    event_actions(c,api,lang,row['enrollment']['event'])
                else:
                    show(c,row,lang)
                    if row.get('kind')=='challenge': ui.note(tr(lang,'This is an API credits request. Its decision does not affect participation. Enroll or enter a paper through Browse Activities.','这是 API 额度申请，审核结果不影响参赛。可在发现活动中加入整场活动或选择单篇论文。'))


@submenu
def management_menu(c,api,lang):
    while True:
        option=choose(lang,[('1','My Managed Activities','管理已有活动'),('2','Create Draft','新建活动草稿'),('3','Cycles','查看轮次')],title=tr(lang,'Manage Activities','活动管理'))
        if option in ('','0'): return
        if option=='1':
            row=page_list(c,api,lang,'managed','events')
            if row: manage_event(c,api,lang,row)
        elif option=='2': submit(c,api,lang,management_path(api),edit_event(c,api,lang))
        elif option=='3': browse_cycles(c,api,lang)


def browse_cycles(c,api,lang):
    data=api.read('cycles'); rows=data['actual']+data['planned']; page=0
    if not rows: ui.note(tr(lang,'No cycles available.','暂无轮次。')); return
    while True:
        options=[]
        for i,row in enumerate(rows[page*10:page*10+10],page*10+1):
            label=cycle_label(row,data,lang)
            options.append((str(i),label,label))
        if (page+1)*10<len(rows): options.append(('n','Next Page','下一页'))
        if page: options.append(('p','Previous Page','上一页'))
        choice=choose(lang,options,title=tr(lang,'Cycles','轮次'))
        if choice in ('','0'): return
        if choice in ('n','p'): page+=1 if choice=='n' else -1
        else: show(c,rows[int(choice)-1],lang)


@submenu
def commands_menu(c,lang):
    groups=[('settings','Overview & Settings','概览与设置'),('discovery','Discover & Saved','发现与收藏'),('content','Read, Download & Share','读取、下载与分享'),('activities','Activity Participation','参加活动'),('management','Activity Management','管理活动'),('account','Account & Authorization','账号与授权')]
    while True:
        choice=choose(lang,[(str(i),en,zh) for i,(_,en,zh) in enumerate(groups,1)],title=tr(lang,'Commands','常用命令'))
        if choice in ('','0'): return
        c.command_help(lang,groups[int(choice)-1][0])


def menu(c,lang):
    ui.header(tr(lang,'Research Workspace','科研工作台'))
    while True:
        api=client(c,lang)
        me=account_status(api)
        ui.section(tr(lang,'Research Workspace','科研工作台'))
        if me and me.get('signedIn'): ui.note(tr(lang,'Account: ','本人账号：')+c.clean(me['account']['email']))
        else: ui.note(tr(lang,'Not signed in · Use Account & Authorization to sign in','尚未登录 · 请进入账号与授权登录'))
        options=[('1','Overview','概览'),('2','Research Settings','科研设置'),('3','Discover & Saved','发现与收藏'),('4','Materials & Sharing','材料与分享'),('5','Activities','活动')]
        if me and me['permissions']['createEvents']: options.append(('6','Manage Activities','活动管理'))
        options += [('7','Account & Authorization','账号与授权'),('8','Commands','常用命令')]
        try:
            hints={'1':'agent, papers and pending work', '2':'fields, tools and workflow', '3':'recommendations and feedback', '4':'read, download and share', '5':'browse, apply and select papers', '6':'publish, review and schedule', '7':'permissions and sign out' if me else 'sign in to your account', '8':'copy commands for scripts'} if lang=='en' else None
            action=choose(lang,options,hints=hints,main=os.environ.get('AC_RESEARCH_PARENT')=='main')
            if action in ('','0'): return 0
            if action=='1': c.render(c.overview(),'status',lang)
            elif action=='2': settings_menu(c,lang); continue
            elif action=='3': discovery_menu(c,api,lang); continue
            elif action=='4': content_menu(c,lang); continue
            elif action=='5': activities_menu(c,api,lang); continue
            elif action=='6' and me and me['permissions']['createEvents']: management_menu(c,api,lang); continue
            elif action=='7':
                while True:
                    signed_in=account_status(api) is not None
                    ui.section(tr(lang,'Account & Authorization','账号与授权'))
                    ui.note(tr(lang,'Administrators and developers sign in by email link, as on the website.','管理员和开发者与网页一致，只能使用邮件链接登录。'))
                    account_options=[('1','Password Sign-In','密码登录'),('2','Email Link Sign-In','邮件链接登录'),('3','Identity & Permissions','身份与权限')]
                    if signed_in: account_options.append(('4','Sign Out','退出本人账号'))
                    option=choose(lang,account_options)
                    if option=='4' and not signed_in:
                        ui.note(tr(lang,'You are not signed in.','你尚未登录。'))
                        continue
                    if option in ('1','2'):
                        argv=['account','login']+(['--email-link'] if option=='2' else [])
                        try: show(c,perform(c,c.parser(lang).parse_args(argv)),lang)
                        except (OSError,ValueError) as exc:
                            ui.note(tr(lang,'Sign-in failed: ','登录未成功：')+c.clean(exc))
                            ui.note(tr(lang,'Choose a sign-in option below to try again.', '请选择下方的登录方式重试。'))
                            continue
                    elif option=='3': show(c,api.read('me'),lang)
                    elif option=='4' and yes(lang,'Sign out this terminal account?','退出终端的本人账号？'): show(c,api.logout(),lang)
                    break
                continue
            elif action=='8': commands_menu(c,lang); continue
        except KeyboardInterrupt:
            ui.note(tr(lang,'Cancelled. Back in Research Workspace.','已取消，返回科研工作台。')); continue
        except (OSError,ValueError) as exc:
            print(c.text('error',lang)+': '+c.clean(exc)); continue
        ui.prompt(c.text('continue',lang))
