// All model resources are resolved from the selected folder, never from a URL in a model.
export const limits = Object.freeze({files:512, total:256*1024*1024, asset:64*1024*1024, json:2*1024*1024});
const extensions = /\.(json|moc3|png|jpe?g|webp|wav|mp3|ogg)$/i;

export function localPath(base, reference, rootDepth = 0) {
  if (typeof reference !== 'string' || !reference || /[\\:%?#\u0000-\u001f]/.test(reference) || reference.startsWith('/')) throw new Error('模型资源只能引用文件夹内的相对路径，不能使用网址。');
  const parts = base ? base.split('/').filter(Boolean) : [];
  for (const part of reference.split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') {
      if (parts.length <= rootDepth) throw new Error('模型资源路径超出了所选文件夹。');
      parts.pop();
    } else parts.push(part);
  }
  return parts.join('/');
}

export function references(json) {
  const refs = json?.FileReferences;
  if (!refs || typeof refs !== 'object' || typeof refs.Moc !== 'string' || !refs.Moc.endsWith('.moc3') || !Array.isArray(refs.Textures) || !refs.Textures.length || refs.Textures.length > 32) throw new Error('需要完整的 Cubism .model3.json、.moc3 和纹理文件。');
  const paths = [refs.Moc, ...refs.Textures];
  if (refs.Textures.some(path => typeof path !== 'string' || !/\.(png|jpe?g|webp)$/i.test(path))) throw new Error('纹理只支持 PNG、JPEG 或 WebP 图片。');
  for (const key of ['Physics','Pose','UserData','DisplayInfo']) if (refs[key]) paths.push(refs[key]);
  if (refs.Motions && (typeof refs.Motions !== 'object' || Array.isArray(refs.Motions))) throw new Error('动作列表格式无效。');
  for (const motions of Object.values(refs.Motions || {})) {
    if (!Array.isArray(motions)) throw new Error('动作分组格式无效。');
    for (const motion of motions) {
      if (!motion || typeof motion.File !== 'string') throw new Error('动作缺少文件。');
      paths.push(motion.File);
      if (motion.Sound) paths.push(motion.Sound);
    }
  }
  if (refs.Expressions && !Array.isArray(refs.Expressions)) throw new Error('表情列表格式无效。');
  for (const expression of refs.Expressions || []) {
    if (!expression || typeof expression.File !== 'string' || typeof expression.Name !== 'string') throw new Error('表情缺少名称或文件。');
    paths.push(expression.File);
  }
  if (paths.length > limits.files || paths.some(path => typeof path !== 'string' || !extensions.test(path))) throw new Error('模型包含过多资源或不支持的资源类型。');
  return [...new Set(paths)];
}

export async function validateFolder(selected) {
  const files = [...selected];
  if (!files.length) throw new Error('请选择导出的模型文件夹。');
  if (files.length > limits.files || files.reduce((sum,file)=>sum+file.size,0) > limits.total) throw new Error('文件夹过大：最多 512 个文件、256 MiB，请选择模型导出目录，不要包含 PSD。');
  const entries = files.filter(file => file.name.endsWith('.model3.json'));
  if (entries.length !== 1) throw new Error(entries.length ? '文件夹中有多个模型入口，请只选择一个模型的导出目录。' : '没有找到 .model3.json；PNG 或 PSD 不能直接作为 Live2D 模型。');
  const entry = entries[0];
  if (entry.size > limits.json) throw new Error('模型入口超过 2 MiB。');
  let json;
  try { json = JSON.parse((await entry.text()).replace(/^\uFEFF/,'')); }
  catch { throw new Error('模型入口不是有效的 JSON 文件。'); }
  const index = new Map();
  for (const file of files) {
    const path = file.webkitRelativePath || file.name;
    if (index.has(path)) throw new Error('模型存在重名资源。');
    index.set(path,file);
  }
  const entryPath = entry.webkitRelativePath || entry.name;
  const base = entryPath.includes('/') ? entryPath.slice(0,entryPath.lastIndexOf('/')) : '';
  const rootDepth = entry.webkitRelativePath?.includes('/') ? 1 : 0;
  const resources = new Map();
  for (const reference of references(json)) {
    const path = localPath(base,reference,rootDepth);
    const file = index.get(path);
    if (!file) throw new Error('缺少模型资源：'+reference);
    if (file.size > limits.asset) throw new Error('单个资源不能超过 64 MiB：'+reference);
    if (/\.json$/i.test(reference)) {
      if (file.size > limits.json) throw new Error('JSON 资源过大：'+reference);
      try { JSON.parse((await file.text()).replace(/^\uFEFF/,'')); }
      catch { throw new Error('JSON 资源损坏：'+reference); }
    }
    resources.set(reference,file);
  }
  const moc = resources.get(json.FileReferences.Moc);
  if (new TextDecoder().decode(await moc.slice(0,4).arrayBuffer()) !== 'MOC3') throw new Error('.moc3 文件头无效，需要有效的原生 MOC3 模型。');
  // Remove audio and unknown file-reference fields before handing anything to the runtime.
  const refs = json.FileReferences;
  const sanitized = {Version:3, FileReferences:{Moc:refs.Moc,Textures:[...refs.Textures]}};
  for (const key of ['Layout','Groups','HitAreas']) if (json[key]) sanitized[key]=json[key];
  for (const key of ['Physics','Pose','DisplayInfo','UserData']) if (refs[key]) sanitized.FileReferences[key]=refs[key];
  if (refs.Expressions) sanitized.FileReferences.Expressions=refs.Expressions.map(({Name,File})=>({Name,File}));
  if (refs.Motions) sanitized.FileReferences.Motions=Object.fromEntries(Object.entries(refs.Motions).map(([group,motions])=>[group,motions.map(({File,FadeInTime,FadeOutTime})=>({File,...(Number.isFinite(FadeInTime)?{FadeInTime}:{}),...(Number.isFinite(FadeOutTime)?{FadeOutTime}:{})}))]));
  return {name:entry.name, json:sanitized, resources, fileCount:resources.size+1};
}

export function parameterInfo(raw) {
  const parameters = raw?.parameters;
  if (!parameters?.ids) return [];
  return Array.from(parameters.ids,(id,index)=>({id:String(id),index,min:parameters.minimumValues[index],max:parameters.maximumValues[index],default:parameters.defaultValues[index]})).filter(p=>[p.min,p.max,p.default].every(Number.isFinite)&&p.max>=p.min);
}

export function createObjectResources(bundle) {
  const urls = new Map();
  for (const [reference,file] of bundle.resources) urls.set(reference,URL.createObjectURL(file));
  return {
    resolve(reference) {
      if (!urls.has(reference)) throw new Error('拒绝加载未声明的模型资源：'+reference);
      return urls.get(reference);
    },
    release() { for (const url of urls.values()) URL.revokeObjectURL(url); urls.clear(); },
  };
}

const scripts = new Map();
function script(src) {
  if (!scripts.has(src)) scripts.set(src,new Promise((resolve,reject)=>{
    const element=document.createElement('script'); element.src=src;
    element.onload=()=>resolve();
    element.onerror=()=>{element.remove();scripts.delete(src);reject(new Error('本地运行库加载失败，请检查安装后刷新。'));};
    document.head.append(element);
  }));
  return scripts.get(src);
}

export async function runtime() {
  await script('/static/vendor/pixi-6.5.10.min.js');
  await script('/static/vendor/pixi-csp-6.5.10.min.js');
  await script('/api/avatar/runtime/core.js');
  if (!window.Live2DCubismCore) throw new Error('Core 文件无效：未找到 Live2DCubismCore。');
  await script('/static/vendor/pixi-live2d-0.4.0.min.js');
  return window.PIXI;
}

export async function createRenderer(bundle,canvas) {
  const PIXI=await runtime();
  const resources=createObjectResources(bundle);
  let app,model,restoreTearShader=()=>{};
  try {
    const coverage=[];
    // Decode before GPU allocation. Large/invalid textures fail with an actionable error.
    for (const name of bundle.json.FileReferences.Textures) {
      const bitmap=await createImageBitmap(bundle.resources.get(name));
      const invalid=bitmap.width>8192 || bitmap.height>8192 || bitmap.width*bitmap.height>32*1024*1024;
      if (invalid){bitmap.close();throw new Error('纹理过大，最大 8192×8192、32 百万像素：'+name);}
      // Small read-only alpha maps keep mesh inspection off empty texture space.
      const factor=Math.min(1,256/Math.max(bitmap.width,bitmap.height)),mask=document.createElement('canvas');
      mask.width=Math.ceil(bitmap.width*factor);mask.height=Math.ceil(bitmap.height*factor);
      const context=mask.getContext('2d',{willReadFrequently:true});context.drawImage(bitmap,0,0,mask.width,mask.height);
      const rgba=context.getImageData(0,0,mask.width,mask.height).data;
      coverage.push({width:mask.width,height:mask.height,alpha:Uint8Array.from({length:mask.width*mask.height},(_,i)=>rgba[i*4+3])});
      bitmap.close();
    }
    app=new PIXI.Application({view:canvas,width:1,height:1,backgroundAlpha:0,antialias:true,resolution:Math.min(devicePixelRatio||1,2),autoDensity:true,autoStart:false});
    if (!app.renderer.gl) throw new Error('浏览器未启用 WebGL，无法显示 Live2D。');
    const settings=new PIXI.live2d.Cubism4ModelSettings({...bundle.json,url:'/local-avatar/'+bundle.name});
    settings.resolveURL=reference=>resources.resolve(reference);
    model=new PIXI.live2d.Live2DModel({autoInteract:false,autoUpdate:false});
    await PIXI.live2d.Live2DFactory.setupLive2DModel(model,settings,{autoInteract:false,autoUpdate:false,motionPreload:'ALL'});
    model.anchor.set(.5,.5); app.stage.addChild(model);
    const raw=model.internalModel.coreModel.getModel();
    // A complete authored idle already drives these axes. Cubism's fallback
    // breath adds another head/body sway on top, which also feeds hidden input
    // into physics while a test motion is holding the head still.
    const idleReference=bundle.json.FileReferences.Motions?.Idle?.[0]?.File,idleSource=bundle.resources.get(idleReference);
    if(idleSource){
      const idle=JSON.parse(await idleSource.text()),ids=new Set((idle.Curves||[]).filter(c=>c.Target==='Parameter').map(c=>c.Id));
      if(['ParamAngleX','ParamAngleY','ParamAngleZ','ParamBodyAngleX','ParamBreath'].every(id=>ids.has(id)))model.internalModel.breath=undefined;
    }
    const wire=new PIXI.Graphics();model.addChild(wire);wire.visible=false;
    let meshMode='',lastMeshDraw=0,meshEdges=0;
    const edgeCache=new Map(),drawableIds=Array.from(raw.drawables.ids);
    const groups={face:id=>/^(Head_Base|Eye_[LR]_Iris|Nose_Volume|Mouth_Closed)$/.test(id),hair:id=>/^Head_(Hair|Ornament_)/.test(id),skirt:id=>/^Skirt_/.test(id)};
    function drawMesh(force=false){
      if(!meshMode)return;
      const now=performance.now();if(!force&&now-lastMeshDraw<50)return;lastMeshDraw=now;
      wire.clear();meshEdges=0;
      const colours=[0x71d7c2,0xf4c876,0xa9a0fa,0x71b9ef],ppu=raw.canvasinfo.PixelsPerUnit,ox=raw.canvasinfo.CanvasOriginX,oy=raw.canvasinfo.CanvasOriginY;
      const pixel=(mask,u,v)=>mask?.alpha[Math.max(0,Math.min(mask.height-1,Math.floor(v*mask.height)))*mask.width+Math.max(0,Math.min(mask.width-1,Math.floor(u*mask.width))) ]||0;
      for(let i=0;i<drawableIds.length;i++){
        if(!groups[meshMode](drawableIds[i])||raw.drawables.opacities[i]<.02)continue;
        if(!edgeCache.has(i)){
          const uv=raw.drawables.vertexUvs[i],indices=raw.drawables.indices[i],mask=coverage[raw.drawables.textureIndices[i]],edges=new Map();
          for(let j=0;j<indices.length;j+=3){
            const a=indices[j],b=indices[j+1],c=indices[j+2];
            if(pixel(mask,(uv[a*2]+uv[b*2]+uv[c*2])/3,(uv[a*2+1]+uv[b*2+1]+uv[c*2+1])/3)<24)continue;
            for(const [u,v] of [[a,b],[b,c],[c,a]])edges.set(u<v?u+':'+v:v+':'+u,[u,v]);
          }
          edgeCache.set(i,[...edges.values()]);
        }
        const positions=raw.drawables.vertexPositions[i];wire.lineStyle(.8/Math.max(.1,Math.abs(model.scale.x)),colours[i%colours.length],.8);
        for(const [a,b] of edgeCache.get(i)){
          wire.moveTo(ox+positions[a*2]*ppu,oy-positions[a*2+1]*ppu);wire.lineTo(ox+positions[b*2]*ppu,oy-positions[b*2+1]*ppu);meshEdges++;
        }
      }
    }
    const params=parameterInfo(raw);
    const displayInfo=bundle.resources.get(bundle.json.FileReferences.DisplayInfo);
    if(displayInfo){
      const info=JSON.parse(await displayInfo.text());
      const names=new Map((Array.isArray(info.Parameters)?info.Parameters:[]).filter(p=>typeof p.Id==='string'&&typeof p.Name==='string').map(p=>[p.Id,p.Name.slice(0,100)]));
      for(const param of params)param.name=names.get(param.id)||param.id;
    }
    // Shade the actual iris draw calls: their UV alpha, blink masks and
    // deformed vertices keep the sweep inside the visible iris at every angle.
    const gl=app.renderer.gl,nativeRenderer=model.internalModel.renderer;
    const irisIndices=drawableIds.map((id,i)=>/^(Eye_[LR]_Iris|ArtMeshIrides[LR])$/.test(id)?i:-1).filter(i=>i>=0);
    const faceIndex=drawableIds.indexOf("ArtMeshFace");
    let activeFace=false,faceShadow=0;
    let activeIris=null,sweepEnabled=false,sweepPhase=-.25,sweepOpacity=0,sweepClearing=false,sweepState='empty';
    const originalShaderSource=gl.shaderSource,originalDrawElements=gl.drawElements;
    const shaderSource=originalShaderSource.bind(gl),drawElements=originalDrawElements.bind(gl);
    gl.shaderSource=(shader,source)=>{
      if(source.includes('gl_FragColor')&&source.includes('u_baseColor')&&source.includes('s_texture0')&&!source.includes('isInside')){
        source=source.replace('void main()', 'uniform vec4 u_tearSweep; uniform vec3 u_tearY; uniform vec3 u_faceShade; void main()');
        const end=source.lastIndexOf('}');
        source=source.slice(0,end)+`float tx=(v_texCoord.x-u_tearSweep.x)/max(u_tearSweep.y,0.00001);
          float ty=(v_texCoord.y-u_tearY.x)/max(u_tearY.y,0.00001);
          float diagonal=(tx+ty)*0.5;
          float covered=1.0-smoothstep(u_tearSweep.z-0.22,u_tearSweep.z+0.22,diagonal);
          float light=mix(covered,1.0-covered,u_tearY.z)*u_tearSweep.w;
          gl_FragColor.rgb=mix(gl_FragColor.rgb,vec3(gl_FragColor.a),light);
          float fy=(v_texCoord.y-u_faceShade.x)/max(u_faceShade.y,0.00001);
          float shade=(1.0-smoothstep(0.38,0.75,fy))*u_faceShade.z;
          gl_FragColor.rgb=mix(gl_FragColor.rgb,gl_FragColor.rgb*vec3(0.59,0.58,0.72),shade);`+source.slice(end);
      }
      shaderSource(shader,source);
    };
    const nativeDraw=nativeRenderer.drawMesh;
    nativeRenderer.drawMesh=function(...args){
      const uv=args[5];
      const index=irisIndices.find(i=>{const a=raw.drawables.vertexUvs[i];return a===uv||(a.buffer===uv.buffer&&a.byteOffset===uv.byteOffset&&a.length===uv.length);});
      activeIris=index===undefined?null:index;
      const faceUv=raw.drawables.vertexUvs[faceIndex];
      activeFace=Boolean(faceUv&&(faceUv===uv||(faceUv.buffer===uv.buffer&&faceUv.byteOffset===uv.byteOffset&&faceUv.length===uv.length)));
      try{return nativeDraw.apply(this,args);}finally{activeIris=null;activeFace=false;}
    };
    const sweepLocations=new Map();
    gl.drawElements=(...args)=>{
      const program=gl.getParameter(gl.CURRENT_PROGRAM);
      if(program){
        if(!sweepLocations.has(program))sweepLocations.set(program,{sweep:gl.getUniformLocation(program,'u_tearSweep'),y:gl.getUniformLocation(program,'u_tearY'),face:gl.getUniformLocation(program,'u_faceShade')});
        const location=sweepLocations.get(program);
        if(location.face!==null){let top=0,bottom=1;if(activeFace){const uv=raw.drawables.vertexUvs[faceIndex];top=Infinity;bottom=-Infinity;for(let j=1;j<uv.length;j+=2){top=Math.min(top,1-uv[j]);bottom=Math.max(bottom,1-uv[j]);}}gl.uniform3f(location.face,top,bottom-top,activeFace?faceShadow:0);}
        if(location.sweep!==null){
          let lo=0,hi=1,top=0,bottom=1;
          if(activeIris!==null){const uv=raw.drawables.vertexUvs[activeIris];lo=Infinity;hi=-Infinity;top=Infinity;bottom=-Infinity;for(let j=0;j<uv.length;j+=2){lo=Math.min(lo,uv[j]);hi=Math.max(hi,uv[j]);top=Math.min(top,1-uv[j+1]);bottom=Math.max(bottom,1-uv[j+1]);}}
          gl.uniform4f(location.sweep,lo,hi-lo,sweepPhase,(activeIris!==null&&sweepEnabled)?0.72*sweepOpacity:0);
          gl.uniform3f(location.y,top,bottom-top,sweepClearing?1:0);
        }
      }
      return drawElements(...args);
    };
    restoreTearShader=()=>{gl.shaderSource=originalShaderSource;gl.drawElements=originalDrawElements;nativeRenderer.drawMesh=nativeDraw;sweepLocations.clear();};
    const overrides=new Map();
    let renderedParameters=Array.from(raw.parameters.values),tearTime=0;
    // Apply manual inputs before physics as well as before Core rendering.
    model.internalModel.on('afterMotionUpdate',()=>{
      for(const [index,value] of overrides)raw.parameters.values[index]=value;
    });
    model.internalModel.on('beforeModelUpdate',()=>{
      for(const [index,value] of overrides)raw.parameters.values[index]=value;
      const shadow=params.find(p=>p.id==='ParamAngryShadow');
      faceShadow=shadow?Math.min(1,raw.parameters.values[shadow.index]*2):0;
      if(shadow)raw.parameters.values[shadow.index]=0;
      const sad=params.find(p=>p.id==='ParamSadTears');
      const crying=sad&&raw.parameters.values[sad.index]>.1;
      for(const [id,offset] of [['ParamTearFallL',0],['ParamTearFallR',.48]]){
        const p=params.find(p=>p.id===id);
        if(p&&!overrides.has(p.index))raw.parameters.values[p.index]=crying?(tearTime*.42+offset)%1:0;
      }
      // Disable the old painted oval; the iris shader supplies the tear light.
      const glint=params.find(p=>p.id==='ParamEyeTearGlint');
      if(glint)raw.parameters.values[glint.index]=0;
      sweepEnabled=Boolean(crying);
      // Soft diagonal edges and eased opacity avoid abrupt on/off transitions.
      const cycle=tearTime%2.4;
      const ease=t=>{t=Math.max(0,Math.min(1,t));return t*t*(3-2*t);};
      sweepClearing=cycle>=1.6;
      sweepState=cycle<.8?'empty':cycle<1.6?'covering':'clearing';
      if(sweepState==='empty'){sweepPhase=-.25;sweepOpacity=0;}
      else {
        const progress=ease((cycle-(sweepClearing?1.6:.8))/.8);
        sweepPhase=-.25+1.5*progress;
        sweepOpacity=sweepClearing?1-progress:progress;
      }
        // The wrapper can restore its parameter cache after Core evaluation.
      // Diagnostics must describe the values used for the displayed vertices.
      renderedParameters=Array.from(raw.parameters.values);
    });
    app.ticker.add(()=>{tearTime+=Math.min(app.ticker.deltaMS,100)/1000;model.update(app.ticker.deltaMS);drawMesh();});
    const size=[model.internalModel.width,model.internalModel.height];
    const eyeIndex=Array.from(raw.drawables.ids).indexOf('Eye_L_Iris');
    const eyeY=eyeIndex>=0?Array.from(raw.drawables.vertexPositions[eyeIndex]).filter((_,i)=>i%2===1):[];
    const candidateFocus=eyeY.length?(raw.canvasinfo.CanvasOriginY-eyeY.reduce((a,b)=>a+b,0)/eyeY.length*raw.canvasinfo.PixelsPerUnit)/raw.canvasinfo.CanvasHeight:.205;
    const focusY=Number.isFinite(candidateFocus)&&candidateFocus>=0&&candidateFocus<=1?candidateFocus:.205;
    return {app,model,params,overrides,size,focusY,
      inspect(){
        return {eyeLayers:drawableIds.flatMap((id,i)=>/Face|Eye|Irides|Image_1[01]/.test(id)?[{id,order:raw.drawables.drawOrders[i],renderOrder:raw.drawables.renderOrders[i]}]:[]),parameters:Object.fromEntries(params.map(p=>[p.id,renderedParameters[p.index]])),tearSweep:{enabled:sweepEnabled,phase:sweepPhase,state:sweepState,opacity:sweepOpacity,irisCount:irisIndices.length},mesh:{mode:meshMode,edges:meshEdges},
          pose:Object.fromEntries(Array.from(raw.drawables.ids).flatMap((id,i)=>{
            if(!['Head_Base','Head_HairBangs','Head_HairLeft','Head_HairRight','Nose_Volume','Mouth_Closed','Eye_L_Iris','Eye_R_Iris','Torso_Flat','Waist_Band','Hand_Left','Hand_Right','Foot_Left','Foot_Right','Leg_Left','Leg_Right','Egg_Back'].includes(id))return [];
            const points=Array.from(raw.drawables.vertexPositions[i]),xs=points.filter((_,j)=>j%2===0),ys=points.filter((_,j)=>j%2===1);
            return [[id,{minX:Math.min(...xs),maxX:Math.max(...xs),minY:Math.min(...ys),maxY:Math.max(...ys),x:xs.reduce((a,b)=>a+b,0)/xs.length,y:ys.reduce((a,b)=>a+b,0)/ys.length}]];
          })),
          skirts:Object.fromEntries(Array.from(raw.drawables.ids).flatMap((id,i)=>String(id).startsWith('Skirt_')?[[id,Array.from(raw.drawables.vertexPositions[i])]]:[]))};
      },
      meshView(value){meshMode=Object.hasOwn(groups,value)?value:'';wire.visible=Boolean(meshMode);if(!meshMode){wire.clear();meshEdges=0;}drawMesh(true);app.renderer.render(app.stage);},
      draw(){drawMesh(true);app.renderer.render(app.stage);},
      running(value){value?app.start():app.stop();},
      destroy(){app.stop();restoreTearShader();wire.destroy();edgeCache.clear();coverage.length=0;model.destroy();app.destroy(false,{children:true,texture:true,baseTexture:true});resources.release();},
    };
  } catch (error) {
    restoreTearShader();model?.destroy(); app?.destroy(false,{children:true,texture:true,baseTexture:true}); resources.release();
    throw error;
  }
}
