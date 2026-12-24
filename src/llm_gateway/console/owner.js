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
      $('#keyValue').textContent = ''
      $('#secret').value = ''
    }
  }
  async function api(url,method='GET',body) {
    const headers = {'Content-Type':'application/json'}
    if (session) headers.Authorization = 'Bearer ' + session
    const r = await fetch('/manage'+url,{method,headers,body:JSON.stringify(body),cache:'no-store',redirect:'error'})
    if (r.status === 401 && session) { location.reload(); throw Error('Session expired') }
    if (!r.ok) throw Error(({
      401:'Check your owner secret.',403:'Access denied by the model or workspace policy.',
      400:'Check the model selection and routing policy.',404:'Application or key unavailable.',
      409:'An application already uses this name.',429:'Provider rate limit reached.',
      503:'No permitted provider is available.'
    })[r.status] || 'Request failed ('+r.status+').')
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
  const signin = () => $('#loginBox').showModal()
  $('#authButton').onclick = () => {
    if (!session) return signin()
    task($('#authButton'), async () => {
      await api('/logout','POST')
      location.reload()
    })
  }
  submit('#loginForm',async () => {
    const {token} = await api('/login','POST',{secret:$('#secret').value.trim()})
    session = token
    $('#loginBox').close()
    setTimeout(() => location.reload(),3600000)
    $('#authButton').textContent = $('#authButton').dataset.logout
    document.body.classList.add('signed')
    clearData()
    await reload()
    go(active?'overview':'apps')
  })
  function clearData() {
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
    const [profile, list] = await Promise.all([api('/me'),api('/apps')])
    if (ticket !== revision) return
    me = profile
    apps = list
    $('#workspace').textContent = me.workspace
    $('#current').replaceChildren(...apps.map(a => new Option(a.name,a.id)))
    $('#appList').replaceChildren()
    if (!apps.length) $('#appList').append(make('p','Create an application to configure routing and issue a gateway key.'))
    for (const a of apps) {
      const row = make('div',null,'row'), info = make('div')
      info.append(make('h2',a.name),make('p',a.description),make('small',[a.environment,a.policy,a.models.join(' → ')].join(' · ')))
      row.append(info,action('Open',async () => {await select(a);go('overview')}),action('Edit',() => editor(a)))
      $('#appList').append(row)
    }
    await select(apps.find(a => a.id===preferred) || apps[0])
  }
  async function select(a) {
    active = a
    const ticket = ++revision
    clearData()
    $('.toolbar').hidden = !a
    if (!a) {navigate();return}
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
      row.append(make('div',k.name),make('small',k.revoked_at?'Revoked':'Active'))
      if (!k.revoked_at) row.append(action('Revoke',async () => {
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
    $('#environment').value=a?.environment||'development'
    $('#policy').value=a?.policy||'local_only'
    $('#auto').checked=a?.automatic??true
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
  function newKey() {
    $('#keyTarget').textContent='Application · '+active.name
    $('#keyForm').reset()
    $('#keyForm').hidden=false
    $('#issued').hidden=true
    $('#keyBox').showModal()
  }
  submit('#keyForm',async()=>{
    const a=active
    const result=await api('/apps/'+a.id+'/keys','POST',{name:$('#keyName').value})
    if ($('#keyBox').open) {
      $('#keyValue').textContent=result.key
      $('#apiUrl').textContent=location.origin+'/v1/chat/completions'
      $('#keyForm').hidden=true
      $('#issued').hidden=false
    }
    await select(a)
  })
  $('#keyBox').oncancel=e=>{if($('#keyForm button').disabled)e.preventDefault()}
  submit('#playForm',async()=>{
    const a=active
    $('#answer').textContent='Running…'
    try {
      const r=await api('/apps/'+a.id+'/play','POST',{model:$('#playModel').value,messages:[{role:'user',content:$('#prompt').value}]})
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
  window.showWorkspace = view => {
    if (view==='devices') {
      $('#subtitle').textContent=session?me?.workspace||'Workspace':'Sign in to manage devices'
      $('#devicePanel').hidden=!session
      if (session) task($('#reloadDevices'),devices)
    }
    const cta=$('#newKey')
    const protectedPage=['apps','play','keys','devices'].includes(view)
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
    cta.hidden=!['overview','apps','keys','play'].includes(view) || (view==='play' && !!active)
    const create=view==='apps'||!active
    cta.textContent=create?'Create application':'New API key'
    cta.onclick=create?()=>editor():newKey
  }
  navigate()
})()
