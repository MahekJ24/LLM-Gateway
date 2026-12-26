// Credentials stay in memory. The only persistent browser preference is the theme.
(() => {
  let session = '', me, apps = [], active, editing, revision = 0
  const make = (tag, text, cls) => {
    const n = document.createElement(tag)
    if (text != null) n.textContent = text
    if (cls) n.className = cls
    return n
  }
  const action = (label, run) => {
    const b = make('button',label,'quiet')
    b.type = 'button'
    b.onclick = () => task(b, run)
    return b
  }
  function message(text) {
    const n = $('dialog[open] .problem') || $('#notice')
    n.textContent = text
    n.hidden = !text
  }
  async function task(button, run) {
    if (button.disabled) return
    message('')
    button.disabled = true
    try { await run() }
    catch(e) { message(e.message || 'Request failed') }
    finally { button.disabled = false }
  }
  for (const dialog of all('dialog')) {
    const problem = make('p','','problem')
    problem.hidden = true
    problem.role = 'alert'
    const close = action('Close', () => dialog.close())
    close.className = 'close'
    dialog.append(problem,close)
    dialog.onclose = () => {
      problem.hidden = true
      $('#pairCode').textContent=''
      $('#teamCode').textContent=''
      $('#keyValue').textContent = ''
      if(dialog.id==='loginBox') {$('#loginForm').reset(); identityMode()}
    }
  }
  async function api(url,method='GET',body,raw=false) {
    const stamp=context
    const headers = {'Content-Type':'application/json'}
    if (session && me) headers['X-Workspace-ID']=me.workspace_id
    if (session) headers.Authorization = 'Bearer ' + session
    const r = await fetch('/manage'+url,{method,headers,body:raw?body:JSON.stringify(body),cache:'no-store',redirect:'error'})
    if(stamp!==context)throw Error('Workspace changed. Refresh this view.')
    if (r.status === 401 && session) { location.reload(); throw Error('Session expired') }
    if (!r.ok && ['/register','/reset','/enroll','/login','/password'].includes(url)) {
      if(r.status===429) throw Error('Too many attempts. Try again in five minutes.')
      if(url==='/login') throw Error('Unable to sign in. Check your credentials.')
      if(url==='/password') throw Error('Check your current password and choose a valid new password.')
      throw Error('Check the code or owner secret and password length. Ask your operator if the code has expired.')
    }
    if(!r.ok&&url.startsWith('/budgets/reconcile/'))throw Error('Charge unavailable or already settled. Refresh your budget.')
    if(!r.ok&&url.endsWith('/rotate')&&r.status===409)throw Error('This key expired, was revoked or already rotated. Refresh the key list.')
    if(!r.ok && url.startsWith('/invitations'))throw Error('Check the email, invitation code and your permissions. Existing members cannot join twice.')
    if(!r.ok && r.status===409 && ['/workspaces','/apps'].includes(url))throw Error('Check the workspace selection, resource limits and application name.')
    if (!r.ok && r.status===409 && url.endsWith('/runs')) throw Error('A benchmark is already running for this application.')
    if (!r.ok && [400,422].includes(r.status) && url.endsWith('/datasets')) throw Error('Invalid dataset. Check case IDs, evaluators and file format.')
    if (!r.ok) throw Error(({
      401:'Check your owner secret.',403:'Access denied by the model or workspace policy.',
      400:'Check the model selection and routing policy.',404:'Application or key unavailable.',
      409:'An application already uses this name.',429:'Traffic, quota or spending limit reached. Check pricing and the output cap.',
      503:'No permitted provider is available.'
    })[r.status] || 'Request failed ('+r.status+').')
    if (url.includes('/export?')&&!url.startsWith('/logs/')) return r.blob()
    return r.json()
  }
  function submit(selector,fn) {
    $(selector).onsubmit = event => {
      event.preventDefault()
      task($(selector+' button:not([type=button])'),fn)
    }
  }
  function go(view) {
    if (location.hash === '#'+view) navigate()
    else location.hash = view
  }
  const modes={
    login:['Sign in','Use your workspace account. Registration requires an invitation.'],
    register:['Create account','Enter your invited email, invitation code and a password of 15–256 characters.'],
    reset:['Reset password','Ask your deployment operator for a recovery code. It expires in 15 minutes. Choose a password of 15–256 characters. All sessions will end.'],
    enroll:['Set password','Use your original owner secret and a new password of 15–256 characters. This retires the secret and signs out all sessions.'],
    legacy:['Sign in','Use the original secret from your operator. To migrate, choose Set a password above.']
  }
  function identityMode(){
    const mode=$('#identityMode').value
    const fields={loginEmail:['login','register','reset'],secret:['legacy','enroll'],password:['login','register','reset','enroll'],identityCode:['register','reset']}
    for(const [id,methods] of Object.entries(fields)){
      const input=$('#'+id)
      input.required=methods.includes(mode)
      input.disabled=input.parentElement.hidden=!input.required
      if(id!=='loginEmail')input.value=''
    }
    $('#password').minLength=mode==='login'?1:15
    $('#password').autocomplete=mode==='login'?'current-password':'new-password'
    $('#forgot').hidden=mode!=='login'
    $('#loginSubmit').textContent=modes[mode][0]
    $('#loginHelp').textContent=modes[mode][1]
    message('')
  }
  $('#identityMode').onchange=identityMode
  $('#forgot').onclick=()=>{$('#identityMode').value='reset';identityMode()}
  const signin = () => {identityMode();$('#loginBox').showModal()}
  $('#authButton').onclick = () => {
    if (!session) return signin()
    task($('#authButton'), async () => {
      await api('/logout','POST')
      location.reload()
    })
  }
  submit('#loginForm',async () => {
    const mode=$('#identityMode').value
    const email=$('#loginEmail').value.trim(),password=$('#password').value,secret=$('#secret').value.trim()
    if(!['login','legacy'].includes(mode)){
      const result=await api('/'+mode,'POST',mode==='enroll'?{secret,password}:{email,password,code:$('#identityCode').value.trim()})
      $('#loginEmail').value=result.email||email
      $('#identityMode').value='login'
      identityMode()
      $('#loginHelp').textContent='Password saved. Sign in to continue.'
      $('#password').focus()
      return
    }
    const {token}=await api('/login','POST',mode==='legacy'?{secret}:{email,password})
    session = token
    $('#loginBox').close()
    setTimeout(() => location.reload(),3600000)
    $('#authButton').textContent = $('#authButton').dataset.logout
    document.body.classList.add('signed')
    clearData()
    await reload()
    go(active?'overview':'apps')
  })
  const manager=()=>['owner','admin'].includes(me?.role)
  const readonly=()=>me?.role==='viewer'
  let context=0
  async function changeWorkspace(id){
    if(id===me.workspace_id)return
    const prior=me.workspace_id
    try{
      await api('/workspaces/'+id+'/switch','POST')
    }catch(e){$('#workspaceSelect').value=prior;throw e}
    context++
    revision++
    evalRevision++
    active=editing=me=null
    apps=[]
    clearData()
    for(const el of all('dialog'))el.close()
    for(const el of all('form'))el.reset()
    for(const id of ['appList','deviceList','evalReport','evalHistory','evalModels','members','pending','choices','dataset','playModel','keyValue','pairCode','teamCode','workspace','current']) $('#'+id).replaceChildren()
    try{
      await reload()
      go('workspaces')
    }catch{location.reload()}
  }
  $('#workspaceSelect').onchange=()=>task($('#workspaceSelect'),()=>changeWorkspace($('#workspaceSelect').value))
  submit('#createWorkspace', async()=>{
    const r=await api('/workspaces','POST',{name:$('#newWorkspace').value,template:$('#template').value})
    await changeWorkspace(r.id)
  })
  submit('#joinTeam',async()=>{
    const result=await api('/invitations/accept','POST',{code:$('#joinCode').value.trim()})
    $('#joinCode').value=''
    await changeWorkspace(result.id)
  })
  submit('#inviteMember',async()=>{
    const result=await api('/invitations','POST',{email:$('#inviteEmail').value,role:$('#inviteRole').value})
    $('#inviteMember').reset()
    $('#teamCode').textContent=result.code
    $('#teamBox').showModal()
    await team()
  })
  function roleOptions(){
    return ['viewer','developer',...(me.role==='owner'?['admin']:[])].map(r=>new Option(r,r))
  }
  async function team(){
    $('#teamManagement').hidden=!manager()
    $('#members').replaceChildren()
    $('#pending').replaceChildren()
    $('#workspaceSummary').textContent=me.workspace+' · '+me.role+' · '+me.template+' template'
    if(!manager())return
    $('#inviteRole').replaceChildren(...roleOptions())
    const data=await api('/members')
    $('#members').replaceChildren()
    $('#pending').replaceChildren()
    const warning='Reducing access revokes this member’s keys, devices and pending invitations in this workspace.'
    for(const m of data.members){
      const row=make('div',null,'row')
      row.append(make('div',m.email))
      if(m.role==='owner'||m.id===me.account_id||m.role==='admin'&&me.role!=='owner')row.append(make('small',m.role))
      else{
        const roles=make('select')
        roles.setAttribute('aria-label','Role for '+m.email)
        roles.replaceChildren(...roleOptions())
        roles.value=m.role
        row.append(roles,action('Save',async()=>{
          if(roles.value===m.role||!confirm('Change role to '+roles.value+'? '+warning))return
          await api('/members/'+m.id,'PUT',{role:roles.value})
          await reload()
        }),action('Remove',async()=>{
          if(!confirm('Remove '+m.email+'? '+warning))return
          await api('/members/'+m.id,'DELETE')
          await reload()
        }))
      }
      $('#members').append(row)
    }
    for(const i of data.pending){
      const row=make('div',null,'row')
      row.append(make('div',i.email+' · '+i.role),make('small','Expires '+new Date(i.expires_at).toLocaleString()))
      if(i.role!=='admin'||me.role==='owner')row.append(action('Cancel',async()=>{
        await api('/invitations/'+i.id,'DELETE')
        await team()
      }))
      $('#pending').append(row)
    }
  }
  let budgetTicket=0
  function budgetTargets(keys){
    const choices=[new Option('Workspace · '+me.workspace,'workspace/'+me.workspace_id)]
    if(active)choices.push(new Option('Application · '+active.name,'application/'+active.id))
    for(const key of keys){
      choices.push(new Option('Key · '+key.name+' · '+(key.prefix||key.id.slice(0,8))+(key.rotated_at||key.revoked_at?' · historical':''),'key/'+key.id))
    }
    $('#budgetTarget').replaceChildren(...choices)
    $('#budgetHint').hidden=true
    $('#budgetPanel').hidden=false
    loadBudget()
  }
  function budgetMode(){
    const mode=$('#budgetMode').value
    $('#budgetAlerts').hidden=!['soft','hybrid'].includes(mode)
    $('#budgetAmount').disabled=mode==='disabled'
  }
  $('#budgetMode').onchange=budgetMode
  const money=value=>'$'+Number(value).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:12})
  function showBudget(data){
    $('#budgetMode').value=data.mode
    $('#budgetAmount').value=Number(data.limit_usd)===0?'':data.limit_usd.replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'')
    for(const item of all('#budgetAlerts input'))item.checked=data.thresholds.includes(Number(item.value))
    budgetMode()
    $('#budgetForm').hidden=false
    const summary=$('#budgetSummary')
    summary.replaceChildren(make('strong',money(data.spent_usd)+' estimated spend · '+money(data.reserved_usd)+' reserved'))
    if(data.unknown)summary.append(make('p','Unpriced or unbounded holds this month · '+data.unknown))
    if(data.alerts.length)summary.append(make('p','Thresholds reached this month · '+data.alerts.join('% · ')+'%','budgetAlert'))
    const list=$('#unconfirmed')
    list.replaceChildren()
    if(data.pending.length)list.append(make('h3','Charges to verify · all months'),make('p','Check the provider record before entering the confirmed charge in USD. Enter 0 only if no charge was incurred. Settlement is final.'))
    for(const hold of data.pending){
      const row=make('div',null,'row'),info=make('div'),input=make('input')
      input.placeholder='USD'
      input.setAttribute('aria-label','Verified USD for '+hold.request_id)
      input.inputMode='decimal'
      info.append(make('strong',hold.model_id+' · '+new Date(hold.created_at).toLocaleString()),make('p','Request '+hold.request_id+' · attempt '+hold.attempt_number+' · held '+(hold.held_usd==null?'unknown':money(hold.held_usd))))
      const ticket=budgetTicket
      row.append(info,input,action('Settle',async()=>{
        const actual_usd=input.value.trim()
        if(!validMoney(actual_usd))throw Error('Enter the confirmed amount in USD.')
        if(!confirm('Record $'+actual_usd+' for this attempt across all affected budgets?'))return
        await api('/budgets/reconcile/'+hold.id,'POST',{actual_usd})
        if(ticket===budgetTicket)await loadBudget()
      }))
      list.append(row)
    }
  }
  const validMoney=value=>/^(0|[1-9][0-9]{0,11})(\.[0-9]{1,12})?$/.test(value)
  async function loadBudget(){
    const ticket=++budgetTicket
    $('#budgetStatus').textContent='Loading budget…'
    $('#budgetForm').hidden=true
    $('#budgetSummary').replaceChildren()
    $('#unconfirmed').replaceChildren()
    try{
      const data=await api('/budgets/'+$('#budgetTarget').value)
      if(ticket!==budgetTicket)return
      showBudget(data)
      $('#budgetStatus').textContent=''
    }catch{
      if(ticket===budgetTicket)$('#budgetStatus').textContent='Unable to load this budget.'
    }
  }
  $('#budgetTarget').onchange=loadBudget
  submit('#budgetForm',async()=>{
    const mode=$('#budgetMode').value,target=$('#budgetTarget'),ticket=budgetTicket
    const limit_usd=mode==='disabled'?'0':$('#budgetAmount').value.trim()
    if(!validMoney(limit_usd)||(mode!=='disabled'&&!Number(limit_usd)))throw Error('Enter a positive USD limit with up to 12 decimal places.')
    const thresholds=Array.from(all('#budgetAlerts input:checked'),i=>Number(i.value))
    target.disabled=true
    $('#budgetStatus').textContent='Saving…'
    try{
      const data=await api('/budgets/'+target.value,'PUT',{mode,limit_usd,thresholds})
      if(ticket!==budgetTicket)return
      showBudget(data)
      $('#budgetStatus').textContent='Saved budget for '+target.selectedOptions[0].textContent
    }catch{
      if(ticket===budgetTicket)$('#budgetStatus').textContent='Unable to save this budget. Refresh and check your access.'
    }finally{target.disabled=false}
  })
  let trafficTicket=0
  const metricsForTraffic=['rpm','tpm','concurrency']
  async function loadLimits(){
    const ticket=++trafficTicket
    $('#trafficForm').hidden=true
    $('#trafficStatus').textContent='Loading limits…'
    try{
      const data=await api('/traffic/'+$('#trafficTarget').value)
      if(ticket!==trafficTicket)return
      for(const name of metricsForTraffic)$('#'+name).value=data[name]??''
      $('#trafficStatus').textContent=''
      $('#trafficForm').hidden=false
    }catch{
      if(ticket===trafficTicket)$('#trafficStatus').textContent='Could not load limits. Refresh to try again.'
    }
  }
  function trafficTargets(keys){
    if(!manager())return
    budgetTargets(keys)
    const targets=[new Option('Workspace · '+me.workspace,'workspace/'+me.workspace_id)]
    if(active)targets.push(new Option('Application · '+active.name,'application/'+active.id))
    for(const key of keys){
      if(!key.revoked_at&&!key.rotated_at&&(!key.expires_at||Date.parse(key.expires_at)>Date.now()))
        targets.push(new Option('Key · '+key.name+' · '+(key.prefix||key.id.slice(0,8)),'key/'+key.id))
    }
    $('#trafficTarget').replaceChildren(...targets)
    $('#trafficHint').hidden=true
    $('#trafficPanel').hidden=false
    loadLimits()
  }
  $('#trafficTarget').onchange=loadLimits
  submit('#trafficForm',async()=>{
    const target=$('#trafficTarget'),ticket=trafficTicket
    const body=Object.fromEntries(metricsForTraffic.map(name=>[name,$('#'+name).valueAsNumber||null]))
    $('#trafficStatus').textContent='Saving…'
    target.disabled=true
    try{
      await api('/traffic/'+target.value,'PUT',body)
      if(ticket===trafficTicket)$('#trafficStatus').textContent='Saved limits for '+target.selectedOptions[0].textContent
    }catch{
      if(ticket===trafficTicket)$('#trafficStatus').textContent='Could not save limits. Refresh and check your access.'
    }finally{target.disabled=false}
  })
  function clearData() {
    budgetTicket++
    $('#budgetPanel').hidden=true
    $('#budgetHint').hidden=false
    for(const id of ['budgetSummary','unconfirmed','budgetTarget'])$('#'+id).replaceChildren()
    trafficTicket++
    $('#trafficPanel').hidden=true
    $('#trafficHint').hidden=false
    $('#trafficTarget').replaceChildren()
    $('#answer').textContent = $('#prompt').value = ''
    $('tbody').replaceChildren()
    $('#keyList').replaceChildren()
    $('#providerList').replaceChildren()
    $('.chart polyline').setAttribute('points','')
    $('.chart svg').setAttribute('aria-label','Hourly requests over the last day')
    $('table').setAttribute('aria-label','Recent application requests')
    for (const n of all('.stats strong,.stats article span:last-child')) n.textContent = '—'
    for (const f of filters) f.replaceChildren(new Option('All','All'))
  }
  async function reload(preferred=active?.id) {
    const ticket = ++revision
    const [profile,list,spaces]=await Promise.all([api('/me'),api('/apps'),api('/workspaces')])
    if (ticket !== revision) return
    me = profile
    apps = list
    $('#workspaceBar').hidden=false
    $('#workspaceSelect').replaceChildren(...spaces.map(w=>new Option(w.name+' · '+w.role,w.id)))
    $('#workspaceSelect').value=me.workspace_id
    $('#workspace').textContent = me.workspace+' · '+me.role
    for(const page of ['play','keys','requests','evals']) $('nav a[href="#'+page+'"]').hidden=readonly()
    $('nav a[href="#devices"]').hidden=!manager()
    $('#current').replaceChildren(...apps.map(a => new Option(a.name,a.id)))
    $('#appList').replaceChildren()
    if (!apps.length) $('#appList').append(make('p','Create an application to configure routing and issue a gateway key.'))
    for (const a of apps) {
      const row = make('div',null,'row'), info = make('div')
      info.append(make('h2',a.name),make('p',a.description),make('small',[a.environment,a.policy,a.models.join(' → ')].join(' · ')))
      row.append(info,action('Open',async () => {await select(a);go('overview')}))
      if(!readonly())row.append(action('Edit',()=>editor(a)))
      $('#appList').append(row)
    }
    await select(apps.find(a => a.id===preferred) || apps[0])
  }
  async function select(a) {
    active = a
    const ticket = ++revision
    clearData()
    $('.toolbar').hidden = !a
    if (!a) {trafficTargets([]);navigate();return}
    $('#current').value = a.id
    const ids = a.models.filter(m => me.models.includes(m))
    $('#playModel').replaceChildren(...(a.automatic?['auto',...ids]:ids).map(id => new Option(id,id)))
    $('#playPolicy').textContent = a.name+' · '+a.policy+' · '+ids.join(' → ')
    for (const model of ids) {
      const row=make('div')
      row.append(make('dt',model.split('/')[0]),make('dd',model.split('/')[1]))
      $('#providerList').append(row)
    }
    $('.middle article:last-child h2').textContent='Assigned models'
    navigate()
    const data = await api('/apps/'+a.id+'/overview')
    if (ticket!==revision) return
    trafficTargets(data.keys)
    const s=data.stats[0], t=data.tokens[0]
    const metrics=[
      [s.requests,'Last 24 hours'],
      [s.p95==null?'—':Math.round(s.p95)+' ms','95th percentile'],
      [s.requests?(100*s.errors/s.requests).toFixed(1)+'%':'—',s.errors+' failed'],
      [t.unknown?'—':t.tokens??'—',t.estimated_usd==null?'Cost unknown':'Est. $'+t.estimated_usd]
    ]
    all('.stats article').forEach((el,i) => {
      el.querySelector('strong').textContent=metrics[i][0]
      el.querySelector('span:last-child').textContent=metrics[i][1]
    })
    const counts=Array(24).fill(0)
    data.series.forEach(point => {if(point.age<24) counts[23-point.age]=point.calls})
    const max=Math.max(1,...counts)
    $('.chart polyline').setAttribute('points',counts.map((n,i) => [580*i/23,110-98*n/max].join(',')).join(' '))
    for (const r of data.requests) {
      const row=make('tr')
      const provider=r.model_id?.split('/')[0] || '—'
      const status=String(r.status??'Pending')
      const tokens=r.input_tokens==null || r.output_tokens==null?'—':r.input_tokens+r.output_tokens
      for (const v of [new Date(r.created_at).toLocaleString(),r.requested_model,provider,status,r.latency_ms==null?'—':Math.round(r.latency_ms)+' ms',tokens]) row.append(make('td',v))
      if (r.status>=400) row.className='error'
      $('tbody').append(row)
      ;[provider,status].forEach((v,i) => {if (!Array.from(filters[i].options).some(o=>o.value===v)) filters[i].add(new Option(v,v))})
    }
    filterRows()
    if (!data.keys.length) $('#keyList').append(make('p','No gateway keys yet. Generate a key for '+a.name+'.'))
    for (const k of data.keys) {
      const row=make('div',null,'row')
      const info=make('div'),expired=k.expires_at&&Date.parse(k.expires_at)<=Date.now()
      const status=k.revoked_at?'Revoked':expired?'Expired':k.rotated_at?'Retiring':k.max_requests&&k.requests_used>=k.max_requests?'Quota reached':'Active'
      info.append(make('strong',k.name+' · '+status),make('small',(k.prefix?k.prefix+'…':'Legacy')+' · '+k.scopes.join(', ')))
      if(k.scopes.includes('inference'))info.append(make('small',(k.models?.join(', ')||'Application models')+' · '+k.requests_used+' / '+(k.max_requests??'∞')+' requests'))
      info.append(make('small','Last used '+(k.last_used_at?new Date(k.last_used_at).toLocaleString():'—')+' · '+(k.expires_at?'Expires '+new Date(k.expires_at).toLocaleString():'No expiry')))
      row.append(info)
      if(!expired&&!k.revoked_at&&!k.rotated_at)row.append(action('Rotate',()=>{
        rotating=k.id
        $('#rotationTarget').textContent=a.name+' · '+k.name+' · '+(k.prefix||'Legacy')
        $('#rotationForm').reset()
        $('#rotationForm').hidden=false
        $('#keyForm').hidden=$('#issued').hidden=true
        $('#keyBox').showModal()
      }))
      if (!expired&&!k.revoked_at) row.append(action('Revoke',async () => {
        if (!confirm('Revoke '+k.name+' for '+a.name+'? Clients using this key will lose access.')) return
        await api('/apps/'+a.id+'/keys/'+k.id,'DELETE')
        if (active===a) await select(a)
      }))
      $('#keyList').append(row)
    }
  }
  $('#current').onchange = () => task($('#current'),()=>select(apps.find(a=>a.id===$('#current').value)))
  $('#refresh').onclick = () => task($('#refresh'),()=>reload())
  function editor(a) {
    editing=a
    $('#editorTitle').textContent=a?'Edit application':'Create application'
    $('#appForm').reset()
    $('#appName').value=a?.name||''
    $('#description').value=a?.description||''
    $('#environment').value=a?.environment||(me.template==='production'?'production':'development')
    $('#policy').value=a?.policy||'local_only'
    $('#auto').checked=a?.automatic??me.templates[me.template]
    $('#policy').disabled=$('#cross').disabled=me.template==='privacy'
    $('#cross').checked=a?.cross_provider??false
    $('#cap').value=a?.max_cost_micros??''
    $('#choices').replaceChildren()
    for (const m of new Set([...(a?.models||[]),...me.models])) {
      if (!me.models.includes(m)) continue
      const row=make('div',null,'row'),label=make('label'),input=make('input')
      input.type='checkbox'
      input.value=m
      input.checked=a?a.models.includes(m):m==='mock/echo'
      label.append(input,' '+m)
      row.append(label,action('Move up',()=>{if(row.previousElementSibling)row.previousElementSibling.before(row)}))
      $('#choices').append(row)
    }
    $('#appBox').showModal()
  }
  submit('#appForm',async()=>{
    const models=Array.from(all('#choices input:checked'),i=>i.value)
    if(!models.length) throw Error('Select at least one model.')
    const policy=$('#policy').value
    const body={models,policy,name:$('#appName').value,description:$('#description').value,environment:$('#environment').value,
      automatic:$('#auto').checked,cross_provider:$('#cross').checked,
      max_cost_micros:$('#cap').value===''?null:Number($('#cap').value),
      providers:policy==='provider_restricted'?[...new Set(models.map(m=>m.split('/')[0]))]:[]}
    const {id}=await api('/apps'+(editing?'/'+editing.id:''),editing?'PUT':'POST',body)
    $('#appBox').close()
    await reload(id)
    go('apps')
  })
  let rotating
  function newKey() {
    $('#rotationForm').hidden=true
    $('#keyModels').replaceChildren(...active.models.map(m=>{
      const label=make('label'),box=make('input')
      box.type='checkbox'
      box.value=m
      box.defaultChecked=true
      label.append(box,' '+m)
      return label
    }))
    $('#keyTarget').textContent='Application · '+active.name
    $('#keyForm').reset()
    $('#keyForm').hidden=false
    $('#issued').hidden=true
    $('#keyBox').showModal()
  }
  async function revealKey(path,body){
    const a=active
    const result=await api('/apps/'+a.id+'/keys'+path,'POST',body)
    if ($('#keyBox').open) {
      $('#keyValue').textContent=result.key
      $('#apiUrl').textContent=location.origin+'/v1/chat/completions'
      $('#keyForm').hidden=$('#rotationForm').hidden=true
      $('#issued').hidden=false
    }
    await select(a)
  }
  submit('#keyForm',async()=>{
    const scopes=Array.from(all('#keyScopes input:checked'),i=>i.value)
    const models=Array.from(all('#keyModels input:checked'),i=>i.value)
    if(!scopes.length||!models.length)throw Error('Select access and at least one model.')
    const expires=$('#keyExpiry').value
    if(expires&&Date.parse(expires)<=Date.now())throw Error('Choose a future expiry.')
    await revealKey('',{name:$('#keyName').value,scopes,models,expires_at:expires?new Date(expires).toISOString():null,max_requests:$('#keyLimit').valueAsNumber||null})
  })
  submit('#rotationForm',()=>revealKey('/'+rotating+'/rotate',{overlap_seconds:$('#overlapSeconds').valueAsNumber}))
  $('#keyBox').oncancel=e=>{if($('#keyBox form button:disabled'))e.preventDefault()}
  submit('#playForm',async()=>{
    const a=active
    $('#answer').textContent='Running…'
    try {
      const r=await api('/apps/'+a.id+'/play','POST',{model:$('#playModel').value,...($('#playMaxTokens').value?{max_tokens:$('#playMaxTokens').valueAsNumber}:{}),messages:[{role:'user',content:$('#prompt').value}]})
      if (active===a) {
        const prompt=$('#prompt').value
        await select(a)
        if (active===a) {
          $('#prompt').value=prompt
          $('#answer').textContent=r.choices[0].message.content+'\n\n'+r.model+' · '+Math.round(r.gateway.latency_ms)+' ms · '+r.gateway.request_id
        }
      }
    } catch(e) {$('#answer').textContent='';throw e}
  })
  async function devices() {
    const rows=await api('/devices'), list=$('#deviceList')
    list.replaceChildren()
    if (!rows.length) list.append(make('p','No devices yet. Pair a machine to make its approved models available here.'))
    for (const d of rows) {
      const row=make('div',null,'row'), info=make('div')
      const status=d.revoked?'Revoked':d.online?'Online · '+d.active+' active':d.paired?'Offline':Date.parse(d.expires_at)<Date.now()?'Expired':'Awaiting pairing'
      info.append(make('h2',d.name),make('small',status+' · '+d.attempts+' attempts in 24h · '+d.id.slice(0,8)))
      for (const m of new Set([...d.models,...d.approved])) {
        const item=make('p',m+' · ')
        if (d.approved.includes(m)) item.append('Approved · '+('ollama/device-'+d.id+'-'+m))
        else item.append(action('Approve cloud transit',async ()=>{
          if (!confirm('The gateway can read prompts and replies for '+m+'. Allow this model to be assigned to applications?')) return
          await api('/devices/'+d.id+'/models','POST',{name:m,allow_cloud_transit:true})
          await reload()
        }))
        info.append(item)
      }
      row.append(info)
      if (!d.revoked) row.append(action('Revoke',async ()=>{
        if (!confirm('Disconnect '+d.name+' and disable all of its models?')) return
        await api('/devices/'+d.id,'DELETE')
        await reload()
      }))
      list.append(row)
    }
  }
  $('#reloadDevices').onclick=()=>task($('#reloadDevices'),devices)
  submit('#registerDevice',async ()=>{
    const result=await api('/devices','POST',{name:$('#deviceName').value})
    $('#deviceName').value=''
    $('#pairCode').textContent=result.code
    $('#pairBox').showModal()
    await devices()
  })
  function qualityGate(r,pinned,root,current,report) {
    const gate=r.gate
    const panel=make('section',null,'gate')
    const title=gate?(gate.passed?'Gate passed':'Gate failed'):r.baseline_id?'Gate pending':'No gate on this run'
    panel.append(make('strong',title,gate?(gate.passed?'approved':'problem'):''))
    if (gate) {
      panel.append(make('p','Compared with '+gate.baseline_id.slice(0,8)))
      if(gate.error) panel.append(make('p','Incomplete or incompatible results'))
      for(const item of gate.models||[]){
        const line=make('div')
        line.append(make('strong',item.model),make('p',percent(item.baseline.pass_rate)+' → '+percent(item.candidate.pass_rate)+' pass · '+item.case_regressions+' newly failing cases'))
        if(item.violations.length) line.append(make('p',item.violations.map(x=>x.replaceAll('_',' ')).join(' · '),'problem'))
        panel.append(line)
      }
      panel.append(action('Download verdict',()=>download(new Blob([JSON.stringify(gate,null,2)],{type:'application/json'}),'gate.json')))
    }
    if(r.status==='completed' && manager()){
      const isPinned=pinned?.run_id===r.id
      const info=make('p',isPinned?'This run is the active baseline.':pinned?'Active baseline · '+pinned.run_id.slice(0,8):'Pin a reference for future runs on this version and model set.')
      panel.append(info)
      const setup=make('details'), fields=make('div',null,'gateFields')
      setup.append(make('summary','Baseline and thresholds'),make('p','Rates use fractions (0.05 = 5%). Leave optional limits blank to disable them. Missing costs fail enabled cost checks.'),fields)
      const inputs={}
      for(const [key,label,initial] of [
        ['min_pass_rate','Minimum pass rate',0],['max_pass_drop','Maximum pass rate drop',0],
        ['max_error_rate','Maximum error rate',0],['max_case_regressions','Allowed newly failing cases',0],
        ['max_p95_ms','P95 ceiling (ms)',''],['max_p95_increase','P95 growth limit',''],
        ['max_cost_usd','Cost ceiling (USD)',''],['max_cost_increase','Cost growth limit','']
      ]){
        const el=make('label',label), input=make('input')
        input.name=key
        input.type='number'
        input.min='0'
        input.step=key==='max_case_regressions'?'1':'any'
        if(key.endsWith('rate')||key==='max_pass_drop') input.max='1'
        if(key==='max_case_regressions') input.max='100'
        input.required=initial!==''
        input.value=pinned?.policy[key]??initial
        el.append(input)
        fields.append(el)
        inputs[key]=input
      }
      setup.append(action('Pin baseline',async()=>{
        const policy={}
        for(const [key,input] of Object.entries(inputs)){
          if(!input.reportValidity()) return
          if(input.value!=='') policy[key]=input.valueAsNumber
        }
        if(!confirm('Use this run as the baseline for future matching benchmarks? Past decisions stay unchanged.')) return
        await api(root+'/baseline','PUT',{baseline_id:r.id,policy})
        if(current()) await evaluations(r.id,r.dataset_id)
      }))
      panel.append(setup)
    }
    report.append(panel)
  }
  let evalRevision=0
  const download=(blob,name)=>{
    const link=make('a')
    link.href=URL.createObjectURL(blob)
    link.download=name
    link.click()
    setTimeout(()=>URL.revokeObjectURL(link.href),1000)
  }
  const percent=v=>v==null?'—':Math.round(100*v)+'%'
  async function evaluations(runId,preferred) {
    const ticket=++evalRevision, root='/apps/'+active.id
    const current=()=>ticket===evalRevision && location.hash==='#evals'
    const [sets,runs,pins]=await Promise.all([api(root+'/datasets'),api(root+'/runs'),api(root+'/baselines')])
    if (!current()) return
    const select=$('#dataset'), report=$('#evalReport'), history=$('#evalHistory')
    select.replaceChildren(...sets.map(d=>new Option(d.name+' · v'+d.version,d.id)))
    if (sets.some(d=>d.id===preferred)) select.value=preferred
    function choices(){
      const d=sets.find(x=>x.id===select.value)
      $('#datasetInfo').textContent=d?d.total+' cases · '+d.allowed_providers.join(', '):'Add a sample or import your first dataset.'
      $('#evalModels').replaceChildren()
      for (const m of active.models.filter(m=>me.models.includes(m))) {
        const label=make('label'), box=make('input')
        box.type='checkbox'
        box.value=m
        box.disabled=!d?.allowed_providers.includes(m.split('/')[0])
        box.checked=!box.disabled && m==='mock/echo'
        label.append(box,' '+m)
        $('#evalModels').append(label)
      }
      for (const id of ['#exportEval','#linesEval','#runEval']) $(id).disabled=!d
    }
    select.onchange=choices
    choices()
    function bind(id,fn){const b=$(id);b.onclick=()=>task(b,fn)}
    bind('#sampleEval',async()=>{
      const d=await api(root+'/datasets','POST',{name:'Echo checks',cases:[
        {id:'echo',prompt:'Hello',evaluator:'exact',expected:'Hello'},
        {id:'format',prompt:'{"ready":true}',evaluator:'json'},
        {id:'math',prompt:'Return only the answer to 2 + 2',expected:'4',evaluator:'reference'}
      ]})
      if(current()) await evaluations(null,d.id)
    })
    bind('#importEval',async()=>{
      const file=$('#evalFile').files[0]
      if (!file || file.size>1048576) throw Error('Choose a JSON or JSONL file up to 1 MiB.')
      const raw=await file.text(), lines=/[.]jsonl$/i.test(file.name)
      const d=await api(root+'/datasets','POST',lines?{jsonl:raw}:raw,!lines)
      if(current()) {$('#evalFile').value=''; await evaluations(null,d.id)}
    })
    for(const [id,format] of [['#exportEval','json'],['#linesEval','jsonl']]) bind(id,async()=>{
      const blob=await api(root+'/datasets/'+select.value+'/export?format='+format)
      if(current()) download(blob,'dataset.'+format)
    })
    bind('#runEval',async()=>{
      const models=Array.from(all('#evalModels input:checked'),x=>x.value)
      if (!models.length || models.length>6) throw Error('Select 1–6 eligible models.')
      const hosted=models.some(m=>m.startsWith('gemini/'))
      if(hosted && !confirm('Send all case prompts and response schemas to Gemini? Charges may apply.')) return
      const started=await api(root+'/runs','POST',{dataset_id:select.value,models,confirm_hosted:hosted})
      if(current()) await evaluations(started.id,select.value)
    })
    bind('#evalRefresh',()=>evaluations(runId,select.value))
    history.replaceChildren()
    if(!runs.length) history.append(make('p','No benchmarks yet.'))
    for(const r of runs){
      const row=make('div',null,'row')
      row.append(make('div',r.name+' · v'+r.version+' · '+new Date(r.created_at).toLocaleString()),make('small',r.gate?(r.gate.passed?'Gate passed':'Gate failed'):r.status),action('View',()=>evaluations(r.id,r.dataset_id)))
      history.append(row)
    }
    report.replaceChildren()
    const id=runId||runs[0]?.id
    if(!id) return
    const r=await api(root+'/runs/'+id)
    if(!current()) return
    report.append(make('h2',r.name+' · v'+r.version+' · '+r.status+' · '+r.results.length+'/'+r.total*r.models.length))
    for(const m of r.comparison){
      const row=make('div',null,'row'), info=make('div')
      info.append(make('strong',m.model),make('p',m.passed+' passed · '+m.quality_failures+' mismatches · '+m.errors+' errors · P95 '+(m.p95_ms==null?'—':Math.round(m.p95_ms)+' ms')+' · '+(m.estimated_usd==null?'Cost unknown':'$'+m.estimated_usd)))
      row.append(info,make('strong',percent(m.pass_rate)+' pass'))
      report.append(row)
    }
    const pinned=pins.find(p=>p.dataset_id===r.dataset_id&&p.models.length===r.models.length&&p.models.every(m=>r.models.includes(m)))
    qualityGate(r,pinned,root,current,report)
    const details=make('details')
    details.append(make('summary','Case results'))
    for(const x of r.results) details.append(make('p',[x.model_id,x.case_id,x.evaluator,x.error||(x.passed?'Pass':'Fail'),percent(x.score)].join(' · ')))
    report.append(details,action('Download report',()=>download(new Blob([JSON.stringify(r,null,2)],{type:'application/json'}),'benchmark.json')))
    if(r.status==='running') setTimeout(()=>{if(current()) evaluations(id,select.value).catch(()=>message('Refresh to check the run.'))},1500)
  }
  async function sessions(){
    const rows=await api('/sessions')
    const list=$('#sessionList')
    list.replaceChildren()
    for(const s of rows){
      const row=make('div',null,'row')
      row.append(make('div',(s.current?'This session':'Session '+s.id.slice(0,8))+' · expires '+new Date(s.expires_at).toLocaleString()))
      if(!s.current)row.append(action('Sign out',async()=>{await api('/sessions/'+s.id,'DELETE');await sessions()}))
      list.append(row)
    }
    $('#revokeOthers').hidden=rows.length<2
  }
  $('#revokeOthers').onclick=()=>task($('#revokeOthers'),async()=>{await api('/sessions/others','DELETE');await sessions()})
  submit('#changePassword',async()=>{
    await api('/password','POST',{current:$('#oldPassword').value,password:$('#newPassword').value})
    $('#changePassword').reset()
    location.reload()
  })
  const geminiPath='/credentials/gemini'
  let credentialRevision=0
  async function credentialStatus(){
    const ticket=++credentialRevision
    const data=await api(geminiPath)
    if(ticket!==credentialRevision)return
    $('#geminiSource').textContent='Source · '+data.source+' · version '+data.version+
      (data.storage_enabled?'':' · Ask the operator to enable encrypted storage.')
    $('#geminiForm').hidden=!data.storage_enabled
    $('#disableGemini').hidden=data.source==='disabled'&&data.version>0
    $('#geminiPanel').hidden=false
  }
  submit('#geminiForm',async()=>{
    const key=$('#geminiKey').value
    $('#geminiKey').value=''
    await api(geminiPath,'PUT',{key})
    await credentialStatus()
  })
  $('#disableGemini').onclick=()=>task($('#disableGemini'),async()=>{
    if(!confirm('Remove the saved key and block use of the shared Gemini key in this workspace?'))return
    await api(geminiPath,'DELETE')
    await credentialStatus()
  })
  let logTicket=0,logCursor=null
  async function activity(more=false){
    const ticket=++logTicket, category=$('#logCategory').value, list=$('#eventsList')
    if(!more){list.replaceChildren();logCursor=null}
    $('#moreLogs').hidden=true
    $('#logStatus').textContent='Loading…'
    const path='?category='+category+(logCursor?'&before='+encodeURIComponent(logCursor):'')
    try{
      const data=await api('/logs'+path)
      if(ticket!==logTicket)return
      for(const e of data.events){
        const row=make('div',null,'row'),info=make('div')
        if(category==='summary')info.append(make('strong',e.requests+' requests · '+e.failures+' failed in the last 24 hours'))
        else{
          info.append(make('strong',e.action||[e.strategy,e.model_id||'No model',e.reason,e.status||'Pending'].join(' · ')))
          info.append(make('p',new Date(e.created_at).toLocaleString()+' · '+(e.actor_role?e.actor_role+' · '+e.actor_id:'Application · '+e.application_id)))
          if(e.attempts?.length)info.append(make('p','Attempts · '+e.attempts.join(' → ')))
          if(e.blocked?.length)info.append(make('p','Blocked · '+e.blocked.join(', ')))
          info.append(make('small','Request · '+e.request_id+(e.target_id?' · Target · '+e.target_id:'')))
        }
        row.append(info);list.append(row)
      }
      logCursor=data.next
      $('#moreLogs').hidden=!logCursor
      $('#logStatus').textContent=list.children.length?'':'No activity visible in this category.'
      $('#exportLogs').onclick=()=>task($('#exportLogs'),async()=>{
        const payload=await api('/logs/export'+path)
        if(ticket!==logTicket)return
        const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}))
        const link=make('a');link.href=url;link.download='activity.json';link.click()
        setTimeout(()=>URL.revokeObjectURL(url),2000)
      })
      $('#exportLogs').hidden=me.role!=='owner'
    }catch{if(ticket===logTicket)$('#logStatus').textContent='Unable to load activity. Refresh to check access.'}
  }
  $('#logCategory').onchange=()=>activity()
  $('#refreshLogs').onclick=()=>activity()
  $('#moreLogs').onclick=()=>activity(true)
  window.showWorkspace = view => {
    logTicket++
    $('#eventsList').replaceChildren()
    $('#exportLogs').hidden=true
    $('#logPanel').hidden=!me
    if(view==='logs'&&me){
      $('#subtitle').textContent=me.workspace+' · '+me.role
      const categories=[['summary','Summary'],['security',me.role==='owner'?'Security':'My security']]
      if(!readonly())categories.push(['operations','Operations'],['requests','Requests and routing'])
      if(manager())categories.push(['audit','Administration'],['finance','Budget changes'])
      $('#logCategory').replaceChildren(...categories.map(([key,label])=>new Option(label,key)))
      activity()
    }
    credentialRevision++
    $('#geminiPanel').hidden=true
    $('#geminiKey').value=''
    if(view==='providers'&&session&&manager())credentialStatus().catch(()=>message('Unable to check credential settings.'))

    if(session&&me&&((readonly()&&['play','keys','requests','evals'].includes(view))||(!manager()&&view==='devices'))){
      go('overview')
      return
    }
    if(session&&readonly())$('.table').hidden=true
    if(view==='workspaces'){
      $('#subtitle').textContent='Membership and access'
      $('#teamPanel').hidden=!me
      if(me)team().catch(()=>message('Unable to load members. Refresh to check permissions.'))
    }
    $('#changePassword').reset()
    $('#accountSecurity').hidden=!session
    if(view==='settings' && session)sessions().catch(()=>message('Could not load sessions.'))
    evalRevision++
    $('#evalFile').value=''
    if (view==='evals') {
      $('#subtitle').textContent=active?.name||'Workspace'
      $('#evalHint').hidden=!!active
      $('#evalPanel').hidden=true
      if(active){
        const stamp=evalRevision+1
        evaluations().then(()=>{if(evalRevision===stamp) $('#evalPanel').hidden=false}).catch(()=>message('Unable to load evaluations.'))
      }
    }
    if (view==='devices') {
      $('#subtitle').textContent=session?me?.workspace||'Workspace':'Sign in to manage devices'
      $('#devicePanel').hidden=!session
      if (session) task($('#reloadDevices'),devices)
    }
    const cta=$('#newKey')
    const protectedPage=['apps','play','keys','devices','evals','workspaces','logs'].includes(view)
    if (!session) {
      if (protectedPage) $('#subtitle').textContent='Sign in to manage your workspace'
      if (view==='apps') $('#appList').textContent='Register your application, choose models and set its routing policy.'
      $('#playForm').hidden=true
      cta.hidden=!protectedPage && view!=='overview'
      cta.textContent=protectedPage?'Sign in':'New API key'
      cta.onclick=signin
      return
    }
    if (['overview','requests','providers','apps','play','keys'].includes(view)) {
      $('#subtitle').textContent=view==='apps'?me?.workspace||'Workspace':active?active.name+' · '+(view==='requests'?'Latest 50 requests':view==='overview'?'Last 24 hours':active.environment):'Create an application to get started'
    }
    $('#playForm').hidden=!active
    cta.hidden=readonly()||!['overview','apps','keys','play'].includes(view) || (view==='play' && !!active)
    const create=view==='apps'||!active
    cta.textContent=create?'Create application':'New API key'
    cta.onclick=create?()=>editor():newKey
  }
  navigate()
})()
