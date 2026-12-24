'use strict';

// This is a view of Phoeyain, not a second companion or another state machine.
window.PhoeyainAvatar=(()=>{
  const $=selector=>document.querySelector(selector);
  const $$=selector=>[...document.querySelectorAll(selector)];
  const stage=$('#avatar-stage'),art=$('#avatar-art');
  let canvas=$('#avatar-canvas');
  let metadata=null,renderer=null,currentBundle=null,visible=false,paused=false,busy=false,epoch=0,installedTried=false;
  let zoom=1,pan={x:0,y:0},pose='front',drag=null,apiClient=null;
  let initialPresentation=new URLSearchParams(location.search).get('display')==='avatar';
  const helpers=()=>import('/static/avatar-model.mjs');
  const message=text=>{const element=$('#avatar-load-message');element.textContent=text;element.classList.toggle('hidden',!text);};
  function pending(text=''){$('#avatar-stage-message').textContent=text;$('#avatar-stage-message').classList.toggle('hidden',!text);}
  function running(){renderer?.running(visible&&!paused&&!document.hidden);}
  function present(value) {
    document.body.classList.toggle('avatar-presentation',value);
    document.documentElement.classList.toggle('avatar-transparent',value);
    $('#avatar-exit-present').classList.toggle('hidden',!value);
    const url=new URL(location.href); value?url.searchParams.set('display','avatar'):url.searchParams.delete('display');
    history.replaceState(null,'',url.pathname+url.search+url.hash);
    requestAnimationFrame(layout);
    (value?$('#avatar-exit-present'):$('#avatar-present')).focus({preventScroll:true});
  }
  function layout() {
    const width=stage.clientWidth,height=stage.clientHeight;
    if (!width||!height) return;
    const mirror=$('#avatar-mirror').checked?-1:1;
    if (renderer) {
      renderer.app.renderer.resize(width,height);
      const [mw,mh]=renderer.size;
      const scale=Math.min((width-36)/mw,(height-65)/mh)*zoom;
      renderer.model.scale.set(scale*mirror,scale);
      renderer.model.position.set(width/2+pan.x,height/2+pan.y+5);
      renderer.draw();
    } else if (art.naturalWidth) {
      const scale=Math.min((width-32)/art.naturalWidth,(height-70)/art.naturalHeight)*zoom;
      art.style.width=art.naturalWidth*scale+'px'; art.style.height=art.naturalHeight*scale+'px';
      art.style.transform=`translate(calc(-50% + ${pan.x}px),calc(-50% + ${pan.y+4}px)) scaleX(${mirror})`;
    }
    $('#avatar-zoom-value').value=Math.round(zoom*100)+'%';
  }
  function setZoom(value){zoom=Math.max(.3,Math.min(4,value));layout();}
  function fit(){zoom=1;pan={x:0,y:0};layout();}
  function faceView(){
    const width=stage.clientWidth,height=stage.clientHeight;
    const [mw,mh]=renderer?renderer.size:[art.naturalWidth,art.naturalHeight];
    if(!mw||!mh)return;
    zoom=3.2;
    const scale=Math.min((width-36)/mw,(height-65)/mh)*zoom;
    pan={x:0,y:height*.36-(height/2+5+((renderer?.focusY??.205)-.5)*mh*scale)};
    layout();running();
  }
  function destroyRenderer(){
    if(renderer){
      renderer.destroy();renderer=null;
      // Destroying Pixi loses its WebGL context. A fresh canvas is required for
      // a subsequent native model; reusing the lost context can report zero
      // shader limits and fail before the replacement model appears.
      const next=canvas.cloneNode(false);canvas.replaceWith(next);canvas=next;
    }
    currentBundle=null;$('#avatar-parameters').replaceChildren();$('#avatar-param-search').value='';paused=false;
    $('#avatar-mesh-view').value='';
  }
  function syncMode() {
    const live=Boolean(renderer);
    art.classList.toggle('hidden',live);canvas.classList.toggle('hidden',!live);
    $('#avatar-live-controls').classList.toggle('hidden',!live);
    $('#avatar-status').textContent=live?'Live2D · 已加载':'立绘预览 · 未绑定';
    $('#avatar-status').classList.toggle('live',live);
    $('#avatar-caption').textContent=live?'开启状态跟随时，形象会呈现她的心情和休息状态；右侧的互动会更新当前状态。':'当前是静态立绘。眼口、头部和裙摆的运动需要拆层绑定后的模型。';
    $$('#avatar-poses button').forEach(button=>button.disabled=live||busy);
    $('#avatar-pause').textContent=paused?'继续':'暂停';$('#avatar-pause').setAttribute('aria-pressed',String(paused));
    running();layout();
  }
  function loadArt(next=pose) {
    destroyRenderer();pose=next;
    const source='/api/avatar/artworks/'+pose;
    if(art.getAttribute('src')!==source){pending('载入立绘…');art.src=source;}
    art.alt=`Phoeyain 坐在蓝白金蛋壳中的${pose==='front'?'正坐':'侧坐'}立绘`;
    $$('#avatar-poses button').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.pose===pose)));
    syncMode();
  }
  function setBusy(value){busy=value;$('#avatar-import').disabled=value;$('#avatar-server-model').disabled=value;$('#avatar-import').textContent=value?'正在检查模型…':'导入模型文件夹';syncMode();}
  async function metadataRefresh(){
    metadata=await apiClient('/avatar');
    $('#avatar-core-status').textContent=metadata.core_ready?'Core 已安装':'未安装 Core';
    $('#avatar-server-model').classList.toggle('hidden',!metadata.model);
    if(metadata.model_error) message(metadata.model_error);
  }
  async function importModel(selected) {
    if(busy)return;
    const current=epoch;
    setBusy(true);message('');pending('检查模型资源…');
    let candidate;
    try {
      const helper=await helpers();
      const bundle=await helper.validateFolder(selected);
      await metadataRefresh();
      if(current!==epoch)return;
      if(!metadata.core_ready)throw new Error(`已检查 ${bundle.fileCount} 个模型文件。尚未安装 Cubism Core；展开下方接入说明安装后重试。`);
      pending('初始化 Live2D…');
      // Release the previous GPU context before reusing its canvas.
      destroyRenderer();syncMode();
      candidate=await helper.createRenderer(bundle,canvas);
      if(current!==epoch){candidate.destroy();candidate=null;return;}
      renderer=candidate;candidate=null;currentBundle=bundle;
      $('#avatar-model-name').textContent=bundle.name;
      $('#avatar-track').checked=false;
      buildControls(bundle);
      stateExpression=null;stateOverrides.clear();await applyCompanionState();
      fit();syncMode();
    } catch(error) {
      candidate?.destroy();
      if(current===epoch){message('未加载：'+error.message);syncMode();}
    } finally {
      if(current===epoch){pending('');setBusy(false);}
    }
  }
  let companionState=null, stateExpression=null;
  const stateOverrides=new Map();
  function clearStateOverrides(){
    if(renderer)for(const [index,value] of stateOverrides)if(renderer.overrides.get(index)===value)renderer.overrides.delete(index);
    stateOverrides.clear();
  }
  async function applyCompanionState(){
    if(!renderer||!companionState||!$('#avatar-state-sync').checked)return;
    const currentRenderer=renderer;
    const sleeping=companionState.activity?.kind==='sleep';
    const mood=companionState.emotion_label;
    const expression=sleeping?'':['开心','安心','雀跃'].includes(mood)?'Smile':['低落','委屈'].includes(mood)?'Sad':'';
    clearStateOverrides();
    if(sleeping){
      const raw=renderer.model.internalModel.coreModel.getModel();
      for(const id of ['ParamEyeLOpen','ParamEyeROpen']){const index=Array.from(raw.parameters.ids).indexOf(id);if(index>=0&&!renderer.overrides.has(index)){const value=sleeping?0:.45;renderer.overrides.set(index,value);stateOverrides.set(index,value);}}
    }
    if(expression!==stateExpression){
      stateExpression=expression;
      const index=(currentBundle?.json.FileReferences.Expressions||[]).findIndex(item=>item.Name===expression);
      $('#avatar-expression').value=index<0?'':String(index);
      try{if(index<0)renderer.model.internalModel.motionManager.expressionManager?.resetExpression();else await renderer.model.expression(index);}
      catch(error){if(renderer===currentRenderer){stateExpression=null;message('状态表情暂未应用：'+error.message);}}
    }
  }
  $('#avatar-state-sync').onchange=()=>{stateExpression=null;clearStateOverrides();if($('#avatar-state-sync').checked)applyCompanionState();};
  function option(value,text){const element=document.createElement('option');element.value=value;element.textContent=text;return element;}
  function buildControls(bundle) {
    const expressions=bundle.json.FileReferences.Expressions||[];
    $('#avatar-expression').replaceChildren(option('','默认表情'),...expressions.map((expression,index)=>option(String(index),expression.Name)));
    $('#avatar-expression-label').classList.toggle('hidden',!expressions.length);
    const motions=[];
    const motionNames={idle:'自然待机',blink:'眨眼',greet:'招呼与口型',look:'视线转动',breathe:'分层呼吸',skirt:'裙摆轻摆','head-nine':'头部九宫格','body-axes':'身体三轴／前倾后仰','hair-rebound':'转头与发梢回弹','turn-review':'转头验收 · 眼球与眨眼'};
    for(const [group,items] of Object.entries(bundle.json.FileReferences.Motions||{})) items.forEach((item,index)=>{
      const stem=item.File.split('/').pop().replace(/\.motion3\.json$/i,'');
      motions.push(option(JSON.stringify([group,index]),motionNames[stem]||group+' · '+(index+1)));
    });
    $('#avatar-motion').replaceChildren(...motions);$('#avatar-motion-field').classList.toggle('hidden',!motions.length);
    $('#avatar-param-count').textContent=renderer.params.length+' 项';
    const rows=renderer.params.map(param=>{
      const row=document.createElement('div');row.className='avatar-param';row.dataset.id=(param.id+' '+(param.name||'')).toLowerCase();
      const label=document.createElement('label'),range=document.createElement('input'),output=document.createElement('output'),reset=document.createElement('button');
      range.type='range';range.id='avatar-param-'+param.index;range.min=param.min;range.max=param.max;range.step=(param.max-param.min)/400||.001;range.value=param.default;range.disabled=param.min===param.max;
      label.htmlFor=range.id;label.textContent=param.name||param.id;label.title=param.id;range.dataset.parameterId=param.id;output.value=Number(param.default).toFixed(2);reset.textContent='恢复驱动';reset.disabled=true;
      function apply(){if(!renderer)return;renderer.overrides.set(param.index,Number(range.value));output.value=Number(range.value).toFixed(2);reset.disabled=false;renderer.model.update(1);renderer.draw();}
      range.oninput=apply;reset.onclick=()=>{if(!renderer)return;renderer.overrides.delete(param.index);range.value=param.default;output.value=Number(param.default).toFixed(2);reset.disabled=true;const raw=renderer.model.internalModel.coreModel.getModel();raw.parameters.values[param.index]=param.default;renderer.model.internalModel.coreModel.saveParameters();renderer.model.update(1);renderer.draw();};
      row.append(label,output,range,reset);return row;
    });
    $('#avatar-parameters').replaceChildren(...rows);
    $('#avatar-param-search').value='';
  }
  async function loadInstalled(){
    if(busy||!metadata?.model)return;
    const current=epoch;
    const model=metadata.model;
    setBusy(true);pending('读取已安装模型…');message('');
    try{
      const files=[];
      // Sequential bounded reads avoid bursts of hundreds of concurrent requests.
      for(const name of model.files){
        if(current!==epoch)return;
        const response=await fetch('/api/avatar/model/'+name.split('/').map(encodeURIComponent).join('/'));
        if(!response.ok)throw new Error('已安装模型资源不可用。');
        const data=await response.blob();
        const file=new File([data],name.split('/').pop(),{type:data.type});
        Object.defineProperty(file,'webkitRelativePath',{value:'model/'+name});files.push(file);
      }
      if(current===epoch){setBusy(false);await importModel(files);}
    }catch(error){if(current===epoch)message(error.message);}
    finally{if(current===epoch){setBusy(false);pending('');}}
  }
  art.onload=()=>{pending('');layout();};
  art.onerror=()=>{pending('立绘加载失败，请刷新页面或重新登录。');};
  $$('#avatar-poses [data-pose]').forEach(button=>button.onclick=()=>{loadArt(button.dataset.pose);fit();message('');});
  $$('.avatar-swatches [data-bg]').forEach(button=>button.onclick=()=>{
    stage.dataset.background=button.dataset.bg;
    $$('.avatar-swatches [data-bg]').forEach(item=>item.setAttribute('aria-pressed',String(item===button)));
  });
  $('#avatar-mirror').onchange=layout;
  $('#avatar-zoom-out').onclick=()=>setZoom(zoom/1.15);$('#avatar-zoom-in').onclick=()=>setZoom(zoom*1.15);$('#avatar-fit').onclick=fit;
  $('#avatar-face-view').onclick=faceView;
  $('#avatar-mesh-view').onchange=event=>renderer?.meshView(event.target.value);
  $('#avatar-present').onclick=()=>present(true);$('#avatar-exit-present').onclick=()=>present(false);
  $('#avatar-import').onclick=()=>$('#avatar-folder').click();
  $('#avatar-folder').onchange=event=>{const selected=[...event.target.files];event.target.value='';if(selected.length)importModel(selected);};
  $('#avatar-server-model').onclick=loadInstalled;
  $('#avatar-unload').onclick=()=>{epoch++;loadArt();fit();message('');};
  $('#avatar-pause').onclick=()=>{paused=!paused;syncMode();};
  $('#avatar-track').onchange=()=>{if(renderer&&!$('#avatar-track').checked)renderer.model.internalModel.focusController.focus(0,0);};
  $('#avatar-expression').onchange=async event=>{
    $('#avatar-state-sync').checked=false;stateExpression=null;clearStateOverrides();
    if(!renderer)return;
    try{const value=event.target.value;if(value==='')renderer.model.internalModel.motionManager.expressionManager?.resetExpression();else if(!await renderer.model.expression(Number(value)))throw new Error('表情资源不可用。');const selected=value===''?null:currentBundle?.json?.FileReferences?.Expressions?.[Number(value)];if(selected?.Name==='Sad'&&currentBundle?.json?.FileReferences?.Motions?.Tears)await renderer.model.motion('Tears',0,3);renderer.model.update(1);renderer.draw();}
    catch(error){message(error.message);}
  };
  $('#avatar-play-motion').onclick=async()=>{
    if(!renderer||!$('#avatar-motion').value)return;
    try{const [group,index]=JSON.parse($('#avatar-motion').value);paused=false;syncMode();if(!await renderer.model.motion(group,index,3))throw new Error('动作没有成功播放，请检查模型资源。');}
    catch(error){message(error.message);}
  };
  $('#avatar-param-search').oninput=event=>{const q=event.target.value.trim().toLowerCase();$$('#avatar-parameters .avatar-param').forEach(row=>row.classList.toggle('hidden',!row.dataset.id.includes(q)));};
  $('#avatar-reset-params').onclick=()=>{$$('#avatar-parameters button:not(:disabled)').forEach(button=>button.click());};
  stage.addEventListener('pointerdown',event=>{
    if(event.target.closest('button,input,select')||event.button!==0)return;
    drag={x:event.clientX,y:event.clientY,pan:{...pan}};stage.setPointerCapture(event.pointerId);stage.focus({preventScroll:true});
  });
  stage.addEventListener('pointermove',event=>{
    if(drag){pan={x:drag.pan.x+event.clientX-drag.x,y:drag.pan.y+event.clientY-drag.y};layout();}
    if(renderer&&$('#avatar-track').checked){const rect=stage.getBoundingClientRect();renderer.model.internalModel.focusController.focus((event.clientX-rect.left)/rect.width*2-1,1-(event.clientY-rect.top)/rect.height*2);}
  });
  for(const name of ['pointerup','pointercancel','lostpointercapture'])stage.addEventListener(name,()=>{drag=null;});
  stage.addEventListener('pointerleave',()=>{if(renderer&&$('#avatar-track').checked)renderer.model.internalModel.focusController.focus(0,0);});
  stage.addEventListener('wheel',event=>{if(event.ctrlKey)return;event.preventDefault();setZoom(zoom*(event.deltaY<0?1.08:1/1.08));},{passive:false});
  stage.addEventListener('keydown',event=>{
    if(event.target!==stage)return;
    if(['+','=','-','0'].includes(event.key)){event.preventDefault();if(event.key==='0')fit();else setZoom(zoom*(event.key==='-'?1/1.15:1.15));}
  });
  document.addEventListener('keydown',event=>{if(event.key==='Escape'&&document.body.classList.contains('avatar-presentation')){event.preventDefault();present(false);}});
  document.addEventListener('visibilitychange',running);
  new ResizeObserver(layout).observe(stage);
  return {
    // Read-only rendering diagnostics for native motion QA; no mutable model/state handles.
    inspect(){return renderer?.inspect()??null;},
    setState(state){companionState=state;applyCompanionState();},
    async open(api){
      const current=epoch;
      apiClient=api;await metadataRefresh();
      if(current!==epoch)return;
      if(!art.hasAttribute('src')&&!renderer)loadArt();
      if(metadata.core_ready&&metadata.model&&!renderer&&!installedTried){installedTried=true;await loadInstalled();}
      if(initialPresentation){initialPresentation=false;present(true);}layout();
    },
    setVisible(value){visible=value;if(!value&&document.body.classList.contains('avatar-presentation'))present(false);running();if(value)requestAnimationFrame(layout);},
    logout(){epoch++;busy=false;visible=false;installedTried=false;initialPresentation=false;destroyRenderer();present(false);art.removeAttribute('src');pending('');message('');setBusy(false);},
  };
})();
