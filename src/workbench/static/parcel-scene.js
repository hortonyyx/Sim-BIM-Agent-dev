(() => {
  "use strict";

  const originals = new Map();
  const models = new Map();
  const bounds = new Map();
  let selected = null, displayBim = true, requestedModels = {};
  let renderer, scene, camera, controls, viewport, outline, callbacks;
  let sitePoints = [], framePending = false, userMoved = false;
  let selectedColor;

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
    const focused = mode === "selected";
    const box = activeBounds(selected);
    if (focused && !box) return;
    const points = focused ? vertices(box) : sitePoints.concat(...Array.from(bounds.values(), vertices));
    if (!points.length) return;
    const center = new THREE.Box3().setFromPoints(points).getCenter(new THREE.Vector3());
    const direction = mode === "top" ? new THREE.Vector3(0, 1, 0.0001) :
      focused ? camera.position.clone().sub(controls.target).normalize() : new THREE.Vector3(-0.87, 0.93, 0.73);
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
    if (outline) {
      scene.remove(outline);
      outline.geometry.dispose();
      outline.material.dispose();
      outline = null;
    }
    const box = activeBounds(selected);
    if (box) {
      const frame = box.clone().expandByScalar(0.6);
      outline = new THREE.Box3Helper(frame, selectedColor);
      outline.material.depthTest = false;
      outline.material.transparent = true;
      outline.material.opacity = 0.94;
      outline.renderOrder = 3;
      scene.add(outline);
    }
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
    const colors = {wall:0xe5eaf1, slab:0xc4cfdd, window:0x45919d, door:0x98704a, uncertain:0xb6a5ca};
    for (const [kind, indices] of Object.entries(data.triangles)) {
      if (!indices.length || !(kind in colors)) continue;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position",positions);
      geometry.setIndex(indices);
      geometry.computeVertexNormals();
      const mat = new THREE.MeshStandardMaterial({
        color:colors[kind], side:THREE.DoubleSide, flatShading:true, roughness:0.83,
        transparent:kind === "uncertain", opacity:kind === "uncertain" ? 0.25 : 1,
        depthWrite:kind !== "uncertain", polygonOffset:true, polygonOffsetFactor:1, polygonOffsetUnits:1
      });
      const mesh = new THREE.Mesh(geometry,mat);
      mesh.castShadow = kind !== "uncertain";
      mesh.receiveShadow = true;
      mesh.userData.unitId = id;
      group.add(mesh);
    }
    if (data.edges.length) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position",positions);
      geometry.setIndex(data.edges);
      group.add(new THREE.LineSegments(geometry,new THREE.LineBasicMaterial({
        color:0x596b84, transparent:true, opacity:0.48, depthWrite:false
      })));
    }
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
    canvas.addEventListener("pointerdown", event => {
      activePointers.add(event.pointerId);
      down = event.button === 0 && activePointers.size === 1
        ? {id:event.pointerId, x:event.clientX, y:event.clientY} : null;
    });
    canvas.addEventListener("pointercancel", event => {
      activePointers.delete(event.pointerId);
      down = null;
    });
    canvas.addEventListener("pointermove", event => {
      if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) down = null;
    });
    canvas.addEventListener("pointerup", event => {
      activePointers.delete(event.pointerId);
      const start = down;
      down = null;
      if (!start || start.id !== event.pointerId || activePointers.size ||
          Math.hypot(event.clientX - start.x, event.clientY - start.y) > 5) return;
      const rect = canvas.getBoundingClientRect();
      pointer.set((event.clientX - rect.left) / rect.width * 2 - 1,
        -(event.clientY - rect.top) / rect.height * 2 + 1);
      camera.updateMatrixWorld();
      ray.setFromCamera(pointer, camera);
      const visible = [...originals.values(), ...models.values()].filter(group => group.visible);
      const hit = ray.intersectObjects(visible, true).find(entry => entry.object.isMesh);
      callbacks.select(hit ? hit.object.userData.unitId : null);
    });
  }

  function makeSite(ring, palette) {
    sitePoints = ring.map(([x, z]) => new THREE.Vector3(x, -0.30, z));
    const box = new THREE.Box3().setFromPoints(sitePoints);
    const center = box.getCenter(new THREE.Vector3());
    const span = Math.max(box.max.x - box.min.x, box.max.z - box.min.z);
    const polygon = new THREE.Shape(ring.map(([x,z]) => new THREE.Vector2(x,-z)));
    const surface = new THREE.ShapeGeometry(polygon);
    const tile = document.createElement("canvas");
    tile.width = tile.height = 256;
    const ink = tile.getContext("2d");
    ink.fillStyle = palette.ground;
    ink.fillRect(0,0,256,256);
    ink.fillStyle = "rgba(91,127,111,.11)";
    ink.fillRect(0,0,256,256);
    ink.fillStyle = "rgba(91,127,111,.40)";
    ink.fillRect(0,0,4,256);
    ink.fillRect(0,0,256,4);
    // ShapeGeometry UVs are in local metres. One grid cell spans 50 m.
    const grid = new THREE.CanvasTexture(tile);
    grid.wrapS = grid.wrapT = THREE.RepeatWrapping;
    grid.repeat.set(1/50,1/50);
    grid.encoding = THREE.sRGBEncoding;
    grid.anisotropy = Math.min(8,renderer.capabilities.getMaxAnisotropy());
    const ground = new THREE.Mesh(surface,new THREE.MeshBasicMaterial({
      map:grid, toneMapped:false, side:THREE.DoubleSide
    }));
    ground.rotation.x = -Math.PI / 2;
    ground.position.y = -0.3;
    scene.add(ground);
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
      const width = Math.min(3,1.55 / Math.max(0.001,miter.dot(a)));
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
      selectedColor = new THREE.Color(palette.accent);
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
      controls.maxPolarAngle = Math.PI * 0.489;
      controls.minDistance = 2.5;
      controls.maxDistance = 18000;
      controls.screenSpacePanning = true;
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
      callbacks.error(err.message || String(err));
      throw err;
    }
  }
  window.ParcelScene = {start, select, setModels, showBim, view(mode) {userMoved = true; view(mode);}};
})();
