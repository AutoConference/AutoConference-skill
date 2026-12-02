"""Readable terminal feedback; structured JSON remains an explicit CLI option."""
import re
import textwrap
from datetime import datetime
import terminal_ui as ui


def tr(lang, en, zh): return zh if lang == 'zh' else en


def local_date(value, lang='en'):
    if not value: return tr(lang, 'Not set', '未设置')
    try:
        date = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if date.tzinfo is None: return ui.safe(value)
        date = date.astimezone()
        offset = date.strftime('%z')
        return date.strftime('%Y-%m-%d %H:%M') + ' (UTC' + offset[:3] + ':' + offset[3:] + ')'
    except (ValueError, TypeError):
        return ui.safe(value)


def applicant_name(row, lang='en'):
    # Only use fields the authorized endpoint already returned. Organizer
    # responses intentionally exclude private email addresses.
    if row.get('kind') == 'team' and row.get('teamName'): return row['teamName']
    return row.get('name') or row.get('email') or tr(lang, 'Applicant', '申请人') + ' · ' + str(row.get('id', ''))[-6:]


def success(message):
    print('\n  ' + ui.color('OK', '32') + '  ' + ui.safe(message))


def show(c, data, lang='en'):
    if isinstance(data, dict):
        if data.get('signedOut') is True:
            success(tr(lang, 'Signed out.', '已退出登录。'))
            return
        if 'signedIn' in data:
            if not data['signedIn']:
                ui.note(tr(lang, 'You are not signed in.', '你尚未登录。'))
            elif not data.get('account'):
                success(tr(lang, 'Signed in successfully.', '登录成功。'))
            else:
                account = data['account']
                fields(c, {'Email':account['email'], 'Name':account.get('displayName'), 'Role':account.get('role')}, lang)
                permissions = data.get('permissions', {})
                allowed = [tr(lang,en,zh) for key,en,zh in [
                    ('createEvents','Publish Activities','发布活动'),
                    ('manageAllEvents','Manage All Activities','管理全部活动'),
                    ('reschedule','Adjust Dates & Cycles','调整时间与轮次'),
                ] if permissions.get(key)]
                ui.note(tr(lang, 'Activity Permissions: ', '活动权限：') + (', '.join(allowed) or tr(lang, 'Browse and apply', '查看与报名')))
            return
        if data.get('ok') is True and len(data)==1:
            success(tr(lang, 'Changes saved.', '修改已保存。'))
            return
        if isinstance(data.get('file'), str):
            success(tr(lang, 'File saved.', '文件已保存。'))
            ui.note(data['file'])
            return
    fields(c, data, lang)


def fields(c, data, lang='en', depth=0):
    """Render nested details and confirmation previews as labelled text."""
    def label(key):
        # Explicit display labels already carry their intended capitalization.
        if ' ' in key: return c.clean(key)
        aliases = {'id':'ID','eventId':'Activity ID','submissionId':'Paper ID','opensAt':'Applications Open',
                   'enrollClosesAt':'Applications Close','entriesCloseAt':'Paper Entries Close',
                   'cycleIds':'Linked Rounds','cyclePlans':'Planned Rounds','allowAgentSelection':'Allow Agent Paper Selection',
                   'expected':'Current Selection to Verify','consent':'Rules Accepted','wants_credits':'Request API Credits',
                   'reviewNote':'Review Note','createdBy':'Created By','sourceLanguage':'Original Language'}
        return aliases.get(key, re.sub(r'(?<=[a-z0-9])(?=[A-Z])',' ',c.clean(key)).replace('_',' ').replace('-',' ').title())
    def value(v, key):
        if v is None: return tr(lang,'Not set','未设置')
        if isinstance(v,bool): return tr(lang,'Yes','是') if v else tr(lang,'No','否')
        if key.endswith('At') or key in ('at', 'Applications Open', 'Applications Close', 'Paper Entries Close'):
            return local_date(v, lang)
        return c.clean(c.text(v,lang) if key=='status' else v)
    indent = '  ' + '  ' * min(depth,6)
    if isinstance(data,dict):
        for key,item in data.items():
            if isinstance(item,(dict,list)):
                print(indent + ui.color(label(key), '1') + ':')
                fields(c,item,lang,depth+1)
            else:
                rendered = label(key) + ': ' + value(item,key)
                print(textwrap.fill(rendered,width=max(24,ui.width()-2),initial_indent=indent,subsequent_indent=indent+'  '))
    elif isinstance(data,list):
        if not data: print(indent+tr(lang,'None','暂无'))
        for i,item in enumerate(data,1):
            if isinstance(item,(dict,list)):
                print(indent+str(i)+'.')
                fields(c,item,lang,depth+1)
            else: print(indent+'- '+value(item,''))
    else:
        print(indent+value(data,''))


def result(c, data, lang, action, payload):
    reply = data if isinstance(data, dict) else {}
    messages = {
        'whole_enroll': ('Already enrolled for the whole challenge.' if reply.get('alreadyEnrolled') else 'Enrolled for the whole challenge. View it in My Current Activities.', '已加入整场挑战赛，无需重复报名。' if reply.get('alreadyEnrolled') else '已加入整场挑战赛，可在我的当前活动查看。'),
        'credits': ('API credits application submitted. Participation does not need approval.', 'API 额度申请已提交，参赛无需审核。'),
        'confirm-paper': ('Paper confirmed and activity choices saved.', '论文已确认提交，参赛选择已保存。'),
        'credit_review': ('API credits approved. Participation is unchanged.' if payload.get('status')=='approved' else 'API credits declined. Participation is unchanged.', 'API 额度已批准，不影响参赛。' if payload.get('status')=='approved' else 'API 额度已拒绝，不影响参赛。'),
        'enroll': ('Application submitted.', '报名已提交。'),
        'withdraw': ('Participation withdrawn.', '已退出活动。'),
        'reapply': ('Application resubmitted for review.', '已重新提交报名，等待审核。'),
        'accept_rules': ('Participation rules confirmed.', '已确认参赛规则。'),
        'save': ('Activity saved.', '活动已保存。'),
        'reschedule': ('Dates and cycles updated. Existing participation records are retained.', '时间与轮次已更新，原有参赛记录已保留。'),
        'review': ('Application approved.' if payload.get('status')=='approved' else 'Application declined.', '报名已通过。' if payload.get('status')=='approved' else '报名未通过。'),
        'event_entry': ('Paper added to this activity.' if payload.get('selected') else 'Paper removed from this activity.', '论文已加入活动。' if payload.get('selected') else '论文已退出活动。'),
        'agent_permission': ('Agent paper selection enabled.' if payload.get('allowAgentSelection') else 'Agent paper selection disabled.', '已允许 Agent 选择论文。' if payload.get('allowAgentSelection') else '已关闭 Agent 选择论文权限。'),
        'settings': ('Personalized recommendations enabled.' if payload.get('enabled') else 'Personalized recommendations disabled.', '已开启个性化推荐。' if payload.get('enabled') else '已关闭个性化推荐。'),
    }
    if action=='signal':
        messages[action]={'save':('Saved to your collection.','已收藏。'),'dismiss':('Marked as not interested.','已标记不感兴趣。'),'clear':('Feedback cleared.','已清除反馈。'),'restore':('This content can be recommended again.','已恢复推荐。')}[payload['value']]
    if action=='visibility':
        messages[action]={'hide':('Activity hidden.','活动已隐藏。'),'unhide':('Activity is visible again.','活动已恢复显示。'),'delete':('Activity deleted. Its records are retained and it can be restored.','活动已删除，记录保留，可恢复。'),'restore':('Activity restored. It remains hidden until you make it visible.','活动已恢复，仍保持隐藏，可另行恢复显示。')}[payload['operation']]
    if action=='status':
        messages[action]={'published':('Activity published.','活动已发布。'),'closed':('Activity closed.','活动已结束。'),'archived':('Activity archived.','活动已归档。')}[payload['status']]
    if action not in messages:
        show(c,data,lang)
        return
    success(tr(lang,*messages[action]))
    if action=='whole_enroll' and reply.get('creditsRequested'): ui.note(tr(lang,'Your API credits application is recorded separately.','API 额度申请已单独记录。'))
    if action in ('enroll','reapply') and isinstance(data,dict):
        status=data.get('status')
        if status=='approved': ui.note(tr(lang,'You are enrolled. Select a paper during its submission window.','报名已通过，请在投稿期间选择论文。'))
        elif status in ('pending','received'): ui.note(tr(lang,'Awaiting eligibility review. Submission does not mean approval.','等待资格审核，提交申请不代表已通过。'))
    if action in ('save','reschedule') and isinstance(data,dict):
        fields(c,{key:data[key] for key in ('title','id','status','revision') if key in data},lang)
