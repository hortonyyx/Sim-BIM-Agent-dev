(() => {
  "use strict";

  const originals = new Map();
  const models = new Map();
  const bounds = new Map();
  let selected = null, displayBim = true, requestedModels = {};
  let renderer, scene, camera, controls, viewport, callbacks;
  let sitePoints = [], framePending = false, userMoved = false;
  const labels = [];
  function saveView() {
    if (!camera) return null;
    return {eye:camera.position.toArray(), target:controls.target.toArray(), bim:displayBim};
  }
  function restoreView(view) {
    if (!view || ![view.eye,view.target].every(a=>Array.isArray(a) && a.length===3 &&
        a.every(v=>Number.isFinite(v) && Math.abs(v)<50000))) return false;
    if(new THREE.Vector3(...view.eye).distanceTo(new THREE.Vector3(...view.target))<2)return false;
    userMoved=true;
    camera.position.set(...view.eye); controls.target.set(...view.target); controls.update();
    draw();return true;
  }
  function updateLabels(distance) {
    const width=viewport.clientWidth, height=viewport.clientHeight;
    const tip=document.getElementById("northArrow");
    tip.style.transform="rotate("+(-controls.getAzimuthalAngle())+"rad)";
    const used=[], zh=document.documentElement.lang==="zh-CN", project=new THREE.Vector3();
    const gap=width<650?85:116;
    const sight=new THREE.Ray(camera.position.clone()), toward=new THREE.Vector3();
    function behindBuilding(point) {
      sight.direction.copy(toward.subVectors(point,camera.position)).normalize();
      for(const box of bounds.values()){
        if(sight.intersectsBox(box))return true;
      }
      return false;
    }
    for (const item of labels) {
      const {kind,point,text}=item;
      const visible = kind==="place" ? distance>800 : kind==="road" ? distance<920 : distance<3800;
      if (visible) project.copy(point).project(camera);
      const x=(1+project.x)*width/2, y=(1-project.y)*height/2;
      if (!visible || project.z>1 || project.z< -1 || x<45 || y<78 || x>width-45 || y>height-54 ||
          used.some(([a,b])=> Math.abs(a-x)<gap && Math.abs(b-y)<(width<650?65:76)) ||
          used.length>=Math.max(7,Math.round(width*height/45000)) || behindBuilding(point)) {
        if (item.el) item.el.hidden=true;
        continue;
      }
      if (!item.el) {
        item.el=document.createElement('span');
        item.el.className='map-label '+kind;
        item.el.setAttribute('aria-hidden','true');
        viewport.appendChild(item.el);
      }
      const title=(zh?text[0]:text[1])||text[0];
      if (item.el.textContent!==title)item.el.textContent=title;
      item.el.hidden=false;
      item.el.style.transform='translate('+Math.round(x)+'px,'+Math.round(y)+'px) translate(-50%,-50%)';
      used.push([x,y]);
    }
  }

  function draw() {
    if (!renderer || framePending) return;
    framePending = true;
    requestAnimationFrame(() => {
      framePending = false;
      const distance = camera.position.distanceTo(controls.target);
      camera.near = Math.max(0.08, Math.min(15, distance / 220));
      camera.far = Math.max(3500, distance + 4200);
      camera.updateProjectionMatrix();
      renderer.render(scene, camera);
      updateLabels(distance);
    });
  }

  function vertices(box) {
    const points = [];
    for (const x of [box.min.x, box.max.x])
      for (const y of [box.min.y, box.max.y])
        for (const z of [box.min.z, box.max.z])
          points.push(new THREE.Vector3(x, y, z));
    return points;
  }

  function view(mode) {
    if (!camera) return;
    if (mode==="in" || mode==="out") {
      const delta=camera.position.clone().sub(controls.target);
      camera.position.copy(controls.target).addScaledVector(delta, mode==="in" ? .73 : 1.37);
      controls.update();draw();return;
    }
    const focused = mode === "selected";
    const box = activeBounds(selected);
    if (focused && !box) return;
    const points = focused ? vertices(box) : sitePoints.concat(...Array.from(bounds.values(), vertices));
    if (!points.length) return;
    const center = new THREE.Box3().setFromPoints(points).getCenter(new THREE.Vector3());
    const direction = mode === "top" ? new THREE.Vector3(0, 1, 0.0001) :
      focused ? camera.position.clone().sub(controls.target).normalize() : new THREE.Vector3(-0.68, 1.18, 0.86);
    direction.normalize();
    const right = new THREE.Vector3().crossVectors(camera.up, direction).normalize();
    const up = new THREE.Vector3().crossVectors(direction, right);
    const tanY = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
    const tanX = tanY * camera.aspect;
    let distance = 0;
    for (const point of points) {
      const delta = point.clone().sub(center);
      const depth = delta.dot(direction);
      distance = Math.max(distance, depth + Math.abs(delta.dot(right)) / tanX,
        depth + Math.abs(delta.dot(up)) / tanY);
    }
    camera.position.copy(center).addScaledVector(direction, Math.max(10, distance * (focused ? 1.28 : 1.07)));
    controls.target.copy(center);
    controls.update();
    draw();
  }

  function activeBounds(id) {
    return displayBim && models.has(id) ? models.get(id).userData.bounds : bounds.get(id);
  }

  function select(id) {
    selected = id || null;
    if (!scene) return;
    draw();
  }

  function updateVisibility(id) {
    const replacement = models.get(id);
    const original = originals.get(id);
    if (replacement) replacement.visible = displayBim;
    if (original) original.visible = !(displayBim && replacement);
  }

  function showBim(enabled) {
    displayBim = Boolean(enabled);
    if (!renderer) return;
    for (const id of models.keys()) updateVisibility(id);
    renderer.shadowMap.needsUpdate = true;
    select(selected);
  }

  function buildModel(id, data) {
    const group = new THREE.Group();
    const positions = new THREE.Float32BufferAttribute(data.positions, 3);
    const srgb=hex=>new THREE.Color(hex).convertSRGBToLinear();
    // Same flat, room-coloured surfaces, blue glazing, amber doors and dark
    // outlines as the single-building viewer, even under the map's tone mapping.
    const colors = {wall:0xdfe3e6,slab:0x9fa8da,window:0x1e5ad2,door:0xa5672a,
      door_open:0xa5672a,passage:0x16877b,passage_open:0x16877b,uncertain:0x8b949e};
    for (const [kind, indices] of Object.entries(data.triangles)) {
      if (!indices.length || !Object.hasOwn(colors,kind)) continue;
      let geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position",positions);
      geometry.setIndex(indices);
      const tints=data.colors?.[kind];
      const hasColors=tints && tints.length*3===indices.length;
      if(hasColors) {
        geometry=geometry.toNonIndexed();
        const values=new Float32Array(indices.length*3);
        tints.forEach((hex,i)=>{
          const tint=srgb(hex);
          for(let k=0;k<3;k++) tint.toArray(values,i*9+k*3);
        });
        geometry.setAttribute("color",new THREE.BufferAttribute(values,3));
      }
      const opacity=kind==="uncertain" ? .32 : kind.endsWith("_open") ? .12 :
          (kind==="door"||kind==="passage") ? .7 : 1;
      const mat = new THREE.MeshBasicMaterial({
        color:hasColors?0xffffff:srgb(colors[kind]), vertexColors:!!hasColors, side:THREE.DoubleSide, toneMapped:false,
        transparent:opacity<1,opacity,depthWrite:opacity===1,polygonOffset:true,polygonOffsetFactor:1,polygonOffsetUnits:1
      });
      const mesh=new THREE.Mesh(geometry,mat);
      mesh.castShadow=opacity===1;
      mesh.userData.unitId=id;
      group.add(mesh);
    }
    if (data.edges.length) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position",positions);
      geometry.setIndex(data.edges);
      group.add(new THREE.LineSegments(geometry,new THREE.LineBasicMaterial({
        color:srgb(0x303030),toneMapped:false,depthWrite:false
      })));
    }
    // A small blue footprint line isolates completed models at district scale.
    // Trace the footprint from the projected floor faces, never the axis-aligned box.
    for (const loop of data.footprints || []) {
      const points=loop.map(([x,z])=>new THREE.Vector3(x,.08,z));
      if(points.length<3)continue;
      const band=[];
      for(let i=0;i<points.length;i++){
        const a=points[i], b=points[(i+1)%points.length], d=b.clone().sub(a);
        const n=new THREE.Vector3(-d.z,0,d.x).normalize().multiplyScalar(.72);
        const v=a.clone().add(n),w=a.clone().sub(n),u=b.clone().add(n),t=b.clone().sub(n);
        band.push(v,w,u,w,t,u);
      }
      group.add(new THREE.Mesh(new THREE.BufferGeometry().setFromPoints(band),new THREE.MeshBasicMaterial({
        color:srgb(0x254fde), toneMapped:false, side:THREE.DoubleSide
      })));
    }
    group.traverse(child=>{child.userData.unitId=id;});
    group.userData.modelId = data.modelId;
    group.userData.bounds = new THREE.Box3(new THREE.Vector3(...data.bounds[0]),new THREE.Vector3(...data.bounds[1]));
    return group;
  }

  function setModels(map) {
    requestedModels = map || {};
    if (!scene || !camera) return;
    for (const [id, previous] of models) {
      if (requestedModels[id]?.modelId === previous.userData.modelId) continue;
      scene.remove(previous);
      for (const obj of previous.children) {
        obj.geometry.dispose();
        obj.material.dispose();
      }
      models.delete(id);
      updateVisibility(id);
    }
    for (const [id, data] of Object.entries(requestedModels)) {
      if (models.has(id) || !bounds.has(id) || data?.unit !== id || !data.positions?.length) continue;
      const group = buildModel(id,data);
      scene.add(group);
      group.updateMatrixWorld(true);
      models.set(id,group);
      updateVisibility(id);
    }
    renderer.shadowMap.needsUpdate = true;
    select(selected);
  }

  function installPicking(canvas) {
    const ray = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let down = null;
    const activePointers = new Set();
    function hitAt(x,y) {
      const rect = canvas.getBoundingClientRect();
      pointer.set((x-rect.left)/rect.width*2-1, -(y-rect.top)/rect.height*2+1);
      camera.updateMatrixWorld();
      ray.setFromCamera(pointer,camera);
      let hit, best=Infinity;
      for(const [id,box] of bounds){
        const group=displayBim && models.has(id) ? models.get(id) : originals.get(id);
        if(!group || !group.visible || !ray.ray.intersectsBox(activeBounds(id) || box))continue;
        const entry=ray.intersectObject(group,true).find(e=>e.object.isMesh);
        if(entry && entry.distance<best){best=entry.distance;hit=id;}
      }
      return hit;
    }
    let pending;
    function leave(){
      if(pending)cancelAnimationFrame(pending);
      pending=null;canvas.style.cursor='grab';callbacks.hover(null);
    }
    canvas.addEventListener("pointerleave",leave);
    canvas.addEventListener("pointerdown", event => {
      leave(); activePointers.add(event.pointerId);
      down = event.button === 0 && activePointers.size === 1
        ? {id:event.pointerId, x:event.clientX, y:event.clientY} : null;
    });
    canvas.addEventListener("pointercancel", event => {
      activePointers.delete(event.pointerId);
      down = null;
    });
    canvas.addEventListener("pointermove", event => {
      if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) down = null;
      if(event.buttons || event.pointerType==="touch" || activePointers.size)return;
      if(pending)cancelAnimationFrame(pending);
      pending=requestAnimationFrame(()=>{
        pending=null;
        const id=hitAt(event.clientX,event.clientY);
        canvas.style.cursor=id?'pointer':'grab';
        callbacks.hover(id,event.offsetX,event.offsetY);
      });
    });
    canvas.addEventListener("pointerup", event => {
      activePointers.delete(event.pointerId);
      const start = down;
      down = null;
      if (!start || start.id !== event.pointerId || activePointers.size ||
          Math.hypot(event.clientX - start.x, event.clientY - start.y) > 5) return;
      const id=hitAt(event.clientX,event.clientY);
      if(id)callbacks.select(id);
    });
  }

  function basemap(detail=false) {
    const data=window.KowloonMap;
    // A higher-resolution central tile covers the parcel all the way to street level.
    const [left,top,right,bottom]=detail ? [-790,-590,1010,1210] : data.extent;
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=Math.min(detail?4096:2048,renderer.capabilities.maxTextureSize);
    const ctx=canvas.getContext("2d",{alpha:false});
    const scale=canvas.width/(right-left);
    ctx.fillStyle="#e9edf0";ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.scale(scale,scale); ctx.translate(-left,-top);
    ctx.lineCap=ctx.lineJoin="round";
    function path(coords){
      ctx.moveTo(coords[0]/2,coords[1]/2);
      for(let i=2;i<coords.length;i+=2)ctx.lineTo(coords[i]/2,coords[i+1]/2);
    }
    function areas(kind,color){
      ctx.fillStyle=color;
      for(const rings of data[kind]){
        ctx.beginPath();rings.forEach(path);ctx.fill("evenodd");
      }
    }
    function lines(kind,color,width){
      ctx.strokeStyle=color;ctx.lineWidth=width;ctx.beginPath();
      data[kind].forEach(path);ctx.stroke();
    }
    areas('commercial','#e3e7e9');
    areas('green','#ccdfce');areas('sea','#afd5ea');areas('water','#afd5ea');
    areas('building','#c7d0d8');
    lines('lane','#f9faf9',2.2);
    lines('rail','#b3bdc8',4.7);
    ctx.setLineDash([4,5]);lines('rail','#fff',2.3);ctx.setLineDash([]);
    const streets={road:7.5,main:11,ramp:7,express:12};
    for(const [kind,width] of Object.entries(streets))lines(kind,'#c5cdd2',width+2.7);
    for(const [kind,width] of Object.entries(streets))lines(kind,
      kind==='express'||kind==='ramp'?'#fae4b7':'#fff',width);
    const order={place:0,station:1,express:2,main:3,road:4};
    for(const [kind,name,x,z] of detail ? [] : data.labels) {
      const text=name.match(/^([^a-zA-Z]+?)\s+([A-Za-z].*)$/u);
      if(kind==='station' && /Exit|出口/.test(name)) continue;
      if(kind==='place' && Math.hypot(x-100,z-310)<510)continue;
      labels.push({kind,point:new THREE.Vector3(x,.2,z),text:text?text.slice(1):[name,name]});
    }
    labels.sort((a,b)=>order[a.kind]-order[b.kind]);
    const texture = new THREE.CanvasTexture(canvas);
    texture.encoding=THREE.sRGBEncoding;
    texture.anisotropy=Math.min(8,renderer.capabilities.getMaxAnisotropy());
    const plane=new THREE.PlaneGeometry(right-left,bottom-top);
    const map=new THREE.Mesh(plane,new THREE.MeshBasicMaterial({map:texture,toneMapped:false}));
    map.rotation.x=-Math.PI/2;
    if(detail) {
      map.renderOrder=-1;
      map.material.polygonOffset=true;
      map.material.polygonOffsetFactor=-1;
      map.material.polygonOffsetUnits=-1;
    }else map.renderOrder=-2;
    map.position.set((left+right)/2,-.3,(top+bottom)/2);
    scene.add(map);
    return map;
  }

  function makeSite(ring, palette) {
    sitePoints = ring.map(([x, z]) => new THREE.Vector3(x, -0.30, z));
    const box = new THREE.Box3().setFromPoints(sitePoints);
    const center = box.getCenter(new THREE.Vector3());
    const span = Math.max(box.max.x - box.min.x, box.max.z - box.min.z);
    const ground=basemap();
    basemap(true);
    const surface=ground.geometry;
    const shadows = new THREE.Mesh(surface,new THREE.ShadowMaterial({opacity:0.22,
      depthWrite:false, polygonOffset:true, polygonOffsetFactor:-1, polygonOffsetUnits:-1}));
    shadows.position.copy(ground.position);
    shadows.rotation.copy(ground.rotation);
    shadows.receiveShadow = true;
    scene.add(shadows);
    // An actual ribbon remains continuous in WebGL renderers that support only 1 px lines.
    const loop = ring.slice();
    if (loop.length && loop[0][0] === loop.at(-1)[0] && loop[0][1] === loop.at(-1)[1]) loop.pop();
    const sides = loop.map(([x,z],i) => {
      const prev = loop[(i+loop.length-1)%loop.length], next = loop[(i+1)%loop.length];
      const a = new THREE.Vector2(-(z-prev[1]),x-prev[0]).normalize();
      const b = new THREE.Vector2(-(next[1]-z),next[0]-x).normalize();
      const miter = a.clone().add(b).normalize();
      const width = Math.min(2,0.94 / Math.max(0.001,miter.dot(a)));
      return [[x-miter.x*width,-0.16,z-miter.y*width],[x+miter.x*width,-0.16,z+miter.y*width]];
    });
    const ribbon = [];
    sides.forEach(([a,b],i) => {
      const [c,d] = sides[(i+1)%sides.length];
      ribbon.push(...a,...b,...c,...b,...d,...c);
    });
    const edge = new THREE.BufferGeometry();
    edge.setAttribute("position",new THREE.Float32BufferAttribute(ribbon,3));
    const border = new THREE.Mesh(edge,new THREE.MeshBasicMaterial({
      color:new THREE.Color(palette.accent).convertSRGBToLinear(), toneMapped:false, side:THREE.DoubleSide,
      polygonOffset:true, polygonOffsetFactor:-2, polygonOffsetUnits:-2
    }));
    scene.add(border);

    scene.add(new THREE.HemisphereLight(0xffffff, 0xc1cbd0, 1.12));
    const sun = new THREE.DirectionalLight(0xfff9ec, 0.98);
    sun.target.position.copy(center);
    sun.position.copy(center).add(new THREE.Vector3(-0.51, 1, 0.30).multiplyScalar(span * 1.5));
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048,2048);
    Object.assign(sun.shadow.camera, {left:-span * 0.72, right:span * 0.72,
      top:span * 0.72, bottom:-span * 0.72, near:1, far:span * 4});
    sun.shadow.camera.updateProjectionMatrix();
    sun.shadow.bias = -0.00018;
    sun.shadow.normalBias = 0.35;
    scene.add(sun, sun.target);
  }

  async function start(payload, hooks) {
    callbacks = hooks;
    try {
      viewport = document.getElementById("viewport");
      const style = getComputedStyle(viewport);
      const color = (name, fallback) => style.getPropertyValue(name).trim() || fallback;
      const palette = {bg:color("--scene-bg","#eef1ed"),ground:color("--scene-ground","#e1e8e2"),
        accent:color("--scene-accent","#177c6a")};
      scene = new THREE.Scene();
      scene.background = new THREE.Color(palette.bg);
      renderer = new THREE.WebGLRenderer({antialias:true, alpha:false, powerPreference:"high-performance"});
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.6));
      renderer.outputEncoding = THREE.sRGBEncoding;
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 0.96;
      renderer.shadowMap.enabled = true;
      renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      renderer.shadowMap.autoUpdate = false;
      renderer.shadowMap.needsUpdate = true;
      const canvas = renderer.domElement;
      canvas.style.cssText = "display:block;width:100%;height:100%;touch-action:none;";
      canvas.setAttribute("aria-label",viewport.getAttribute("aria-label") || "3D");
      viewport.appendChild(canvas);
      camera = new THREE.PerspectiveCamera(38,1,0.18,35000);
      camera.position.set(-450,650,730);
      controls = new THREE.OrbitControls(camera,canvas);
      controls.maxPolarAngle = Math.PI * 0.463;
      controls.minDistance = 2.5;
      controls.maxDistance = 5800;
      controls.screenSpacePanning = false;
      controls.addEventListener("change",draw);
      controls.addEventListener("start",() => {userMoved = true;});
      installPicking(canvas);
      for (const unit of payload.units) {
        if (unit.bounds) bounds.set(unit.id, new THREE.Box3(
          new THREE.Vector3(...unit.bounds[0]),new THREE.Vector3(...unit.bounds[1])));
      }
      makeSite(payload.ring,palette);
      setModels(requestedModels);
      function resize() {
        const w = Math.max(1,viewport.clientWidth), h = Math.max(1,viewport.clientHeight);
        renderer.setSize(w,h,false);
        camera.aspect = w/h;
        camera.updateProjectionMatrix();
        if (!userMoved) view("all");
        draw();
      }
      resize();
      new ResizeObserver(resize).observe(viewport);
      let next = 0, done = 0;
      const loader = new THREE.GLTFLoader();
      callbacks.progress(0,payload.units.length);
      async function loadUnits() {
        while (next < payload.units.length) {
          const unit = payload.units[next++];
          try {
            const binary = atob(unit.glb);
            const bytes = new Uint8Array(binary.length);
            for (let i=0; i<binary.length; i++) bytes[i]=binary.charCodeAt(i);
            const gltf = await new Promise((resolve,reject) => loader.parse(bytes.buffer,"",resolve,reject));
            const group = gltf.scene;
            group.traverse(mesh => {
              if (!mesh.isMesh) return;
              const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
              for (const material of materials) {
                material.side = THREE.DoubleSide;
                if (material.metalness !== undefined) material.metalness = Math.min(0.14,material.metalness);
              }
              mesh.userData.unitId = unit.id;
              mesh.castShadow = true;
              mesh.receiveShadow = true;
            });
            scene.add(group);
            group.updateMatrixWorld(true);
            originals.set(unit.id,group);
            if (!bounds.has(unit.id)) bounds.set(unit.id,new THREE.Box3().setFromObject(group));
            updateVisibility(unit.id);
            done++;
            callbacks.progress(done,payload.units.length);
            if (done % 12 === 0) draw();
          } catch (err) {
            throw new Error(unit.id + " · " + (err.message || err));
          }
        }
      }
      await Promise.all(Array.from({length:4}, loadUnits));
      renderer.shadowMap.needsUpdate = true;
      if (!userMoved) view("all");
      select(selected);
      canvas.dataset.ready = "true";
    } catch (err) {
      callbacks.error?.(err.message || String(err));
      throw err;
    }
  }
  window.ParcelScene = {start, select, setModels, showBim, saveView, restoreView, draw, view(mode) {userMoved = true; view(mode);}};
})();
