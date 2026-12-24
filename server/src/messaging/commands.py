"""Compatibility facades stay behind a common on-wire command vocabulary."""
QQ_OPERATIONS={'get_status':'health','get_login_info':'account','get_group_list':'list_channels',
               'get_image':'get_image','get_msg':'get_quote','get_group_member_list':'list_members'}


def command_from_legacy(platform,value):
    if platform=='qq':
        action=value['action'];params=value.get('params',{});rid=value['echo']
        if action in {'send_group_msg','send_private_msg'}:
            if any(p.get('type')!='text' for p in params['message']):raise ValueError('Only text sends are supported')
            private=action=='send_private_msg'
            return {'type':'command','platform':platform,'request_id':rid,'operation':'send_text',
                    'params':{'channel_id':str(params['user_id' if private else 'group_id']),
                        **({'channel_kind':'private'} if private else {}),'text':''.join(p['data']['text'] for p in params['message'])}}
        return {'type':'command','platform':platform,'request_id':rid,'operation':QQ_OPERATIONS[action],'params':params}
    return {'type':'command','platform':platform,'request_id':value['seq'],
            'operation':'list_channels' if value['type']=='sync_channels' else 'send_text',
            'params':{} if value['type']=='sync_channels' else {'channel_id':value['target_id'],'text':value['text']}}


def qq_native_command(value):
    op=value['operation'];params=value.get('params',{});rid=value['request_id']
    if op=='send_text':
        private=params.get('channel_kind')=='private'
        return {'action':'send_private_msg' if private else 'send_group_msg','echo':rid,
            'params':{'user_id' if private else 'group_id':int(params['channel_id']),
            'message':[{'type':'text','data':{'text':params['text']}}]}}
    action={v:k for k,v in QQ_OPERATIONS.items()}[op]
    return {'action':action,'echo':rid,'params':params}


def result_to_legacy(platform,value,operation):
    data=value.get('data') or {}
    if platform=='qq':
        if operation=='account':data={'user_id':int(data['id'])} if data.get('id') else {}
        elif operation=='list_channels':data=[{'group_id':int(v['id']),'group_name':v['name']} for v in data.get('items',[]) if v.get('kind','group')=='group']
        elif operation=='list_members':data=[{'user_id':int(v['id'])} for v in data.get('items',[])]
        return {'echo':value['request_id'],'status':'ok' if value.get('success') else 'failed',
                'retcode':0 if value.get('success') else 1,'data':data}
    return {'type':'send_result','seq':value['request_id'],'success':value.get('success') is True,
            'server_id':data.get('message_id'),'error':value.get('error',''),
            **({'groups':[{'id':v['id'],'name':v['name'],**({'members':v['members']} if 'members' in v else {})} for v in data.get('items',[])]} if operation=='list_channels' else {})}
