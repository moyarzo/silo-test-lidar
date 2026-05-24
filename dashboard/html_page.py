"""
dashboard/html_page.py
-----------------------
Dashboard web con geometría real del silo:
  - Cuerpo rectangular 3.48×3.48×5.95m
  - Tolva troncopiramidal inferior 0.78m
  - Vista 3D con wireframe del silo real + nube de puntos
  - Indicador de zona (tolva / rectangular)
"""


def build_dashboard_html() -> str:
    return r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>LiDAR Silo Monitor</title>
<style>
  :root {
    --bg0:#0d0f14;--bg1:#141720;--bg2:#1c2030;--bg3:#242840;
    --accent:#1D9E75;--accent2:#EF9F27;--accent3:#378ADD;
    --danger:#E24B4A;--warn:#EF9F27;
    --text0:#e8eaf0;--text1:#9ba3b8;--text2:#5a6280;
    --border:rgba(255,255,255,0.07);--radius:8px;
    --mono:'Courier New','Lucida Console',monospace;
  }
  *{box-sizing:border-box;margin:0;padding:0;}
  body{font-family:var(--mono);background:var(--bg0);color:var(--text0);min-height:100vh;padding:1.5rem;}
  .header{display:flex;align-items:center;gap:1rem;margin-bottom:1.5rem;border-bottom:.5px solid var(--border);padding-bottom:1rem;}
  .header-title{font-size:13px;letter-spacing:.1em;color:var(--text1);text-transform:uppercase;}
  .header-sub{font-size:11px;color:var(--text2);margin-top:2px;}
  .status-dot{width:9px;height:9px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 3px rgba(29,158,117,.2);flex-shrink:0;transition:background .3s;}
  .status-dot.disconnected{background:var(--danger);box-shadow:0 0 0 3px rgba(226,75,74,.2);}
  .ts{margin-left:auto;font-size:11px;color:var(--text2);}
  .cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:1.25rem;}
  .card{background:var(--bg2);border:.5px solid var(--border);border-radius:var(--radius);padding:14px 18px;}
  .card-label{font-size:10px;letter-spacing:.08em;color:var(--text2);text-transform:uppercase;margin-bottom:6px;}
  .card-value{font-size:26px;color:var(--text0);line-height:1;}
  .card-value.g{color:var(--accent);}
  .card-value.a{color:var(--accent2);}
  .card-value.b{color:var(--accent3);}
  .card-unit{font-size:11px;color:var(--text2);margin-top:4px;}
  .zone-badge{display:inline-block;font-size:10px;padding:2px 8px;border-radius:3px;margin-top:6px;letter-spacing:.05em;}
  .zone-rect{background:rgba(55,138,221,.15);color:var(--accent3);}
  .zone-hopper{background:rgba(239,159,39,.15);color:var(--accent2);}
  .fillbar-wrap{background:var(--bg2);border:.5px solid var(--border);border-radius:var(--radius);padding:12px 18px;margin-bottom:1.25rem;}
  .fillbar-label{font-size:10px;letter-spacing:.07em;color:var(--text2);text-transform:uppercase;margin-bottom:8px;}
  .fillbar-track{background:var(--bg3);border-radius:4px;height:14px;overflow:hidden;position:relative;}
  .fillbar-fill{height:100%;border-radius:4px;background:var(--accent);width:0%;transition:width .6s ease;}
  .fillbar-hopper{position:absolute;top:0;bottom:0;background:rgba(239,159,39,.25);border-right:1px solid var(--accent2);}
  .fillbar-ticks{display:flex;justify-content:space-between;font-size:9px;color:var(--text2);margin-top:4px;}
  .main-grid{display:grid;grid-template-columns:minmax(0,1fr) 280px;gap:14px;margin-bottom:1.25rem;}
  .panel{background:var(--bg1);border:.5px solid var(--border);border-radius:var(--radius);padding:14px;}
  .panel-title{font-size:10px;letter-spacing:.07em;color:var(--text2);text-transform:uppercase;margin-bottom:10px;}
  #canvas3d{width:100%;border-radius:4px;cursor:grab;display:block;background:var(--bg0);}
  .hint3d{font-size:9px;color:var(--text2);text-align:center;margin-top:6px;}
  .side{display:flex;flex-direction:column;gap:10px;}
  .stat-row{display:flex;justify-content:space-between;font-size:12px;padding:4px 0;border-bottom:.5px solid var(--border);}
  .stat-row:last-child{border-bottom:none;}
  .stat-key{color:var(--text1);}
  .stat-val{color:var(--text0);}
  .config-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;}
  .config-field label{font-size:10px;color:var(--text2);letter-spacing:.06em;text-transform:uppercase;display:block;margin-bottom:4px;}
  .config-field input[type=number]{width:100%;background:var(--bg3);border:.5px solid var(--border);border-radius:4px;color:var(--text0);font-family:var(--mono);font-size:13px;padding:6px 10px;outline:none;}
  .config-field input[type=number]:focus{border-color:var(--accent);}
  .btn-apply{margin-top:10px;width:100%;padding:8px;background:transparent;border:.5px solid var(--accent);border-radius:4px;color:var(--accent);font-family:var(--mono);font-size:12px;cursor:pointer;letter-spacing:.05em;transition:background .2s;}
  .btn-apply:hover{background:rgba(29,158,117,.12);}
  .trend-wrap{background:var(--bg1);border:.5px solid var(--border);border-radius:var(--radius);padding:14px;}
  @media(max-width:800px){.cards{grid-template-columns:repeat(2,1fr);}.main-grid{grid-template-columns:1fr;}}
</style>
</head>
<body>

<div class="header">
  <div class="status-dot" id="statusDot"></div>
  <div>
    <div class="header-title">Sistema LiDAR · Monitor de Silo</div>
    <div class="header-sub">Velodyne VLP-16 · Rect 3.48×3.48×5.95m + Tolva 0.78m</div>
  </div>
  <div class="ts" id="ts">—</div>
</div>

<div class="cards">
  <div class="card">
    <div class="card-label">Nivel</div>
    <div class="card-value g" id="v-nivel">—</div>
    <div class="card-unit">metros desde fondo</div>
    <div class="zone-badge" id="zone-badge">—</div>
  </div>
  <div class="card">
    <div class="card-label">Llenado</div>
    <div class="card-value" id="v-pct">—</div>
    <div class="card-unit">% del volumen total</div>
  </div>
  <div class="card">
    <div class="card-label">Volumen</div>
    <div class="card-value a" id="v-vol">—</div>
    <div class="card-unit">m³ de producto</div>
  </div>
  <div class="card">
    <div class="card-label">Masa</div>
    <div class="card-value b" id="v-masa">—</div>
    <div class="card-unit">toneladas</div>
  </div>
</div>

<div class="fillbar-wrap">
  <div class="fillbar-label">Nivel de llenado — tolva (ámbar) · cuerpo rectangular (verde)</div>
  <div class="fillbar-track">
    <div class="fillbar-hopper" id="fillbar-hopper" style="left:0;width:0%;"></div>
    <div class="fillbar-fill" id="fillbar"></div>
  </div>
  <div class="fillbar-ticks"><span>0%</span><span>25%</span><span>50%</span><span>75%</span><span>100%</span></div>
</div>

<div class="main-grid">
  <div class="panel">
    <div class="panel-title">Vista 3D · Nube de puntos + geometría del silo</div>
    <canvas id="canvas3d" height="340"></canvas>
    <div class="hint3d">Arrastre para rotar · Rueda para zoom</div>
  </div>

  <div class="side">
    <div class="panel">
      <div class="panel-title">Diagnóstico</div>
      <div class="stat-row"><span class="stat-key">Puntos totales</span><span class="stat-val" id="s-total">—</span></div>
      <div class="stat-row"><span class="stat-key">Inliers RANSAC</span><span class="stat-val" id="s-inliers">—</span></div>
      <div class="stat-row"><span class="stat-key">RMSE plano</span><span class="stat-val" id="s-rmse">—</span></div>
      <div class="stat-row"><span class="stat-key">Inclin. X (a)</span><span class="stat-val" id="s-a">—</span></div>
      <div class="stat-row"><span class="stat-key">Inclin. Y (b)</span><span class="stat-val" id="s-b">—</span></div>
      <div class="stat-row"><span class="stat-key">Vol. total silo</span><span class="stat-val" id="s-maxvol">—</span></div>
      <div class="stat-row"><span class="stat-key">H tolva / H rect</span><span class="stat-val">0.78m / 5.95m</span></div>
    </div>

    <div class="panel">
      <div class="panel-title">Configuración</div>
      <div class="config-grid">
        <div class="config-field" style="grid-column:1/-1">
          <label>Densidad granel (kg/m³)</label>
          <input type="number" id="cfg-dens" step="10" min="100" max="2000" value="750">
        </div>
      </div>
      <div style="font-size:10px;color:var(--text2);margin-top:8px;line-height:1.6;">
        Geometría fija:<br>
        Rect 3.48 × 3.48 × 5.95 m<br>
        Tolva: 3.48×3.48 → 2.78×2.78, h=0.78m<br>
        Sensor: borde pared lateral, techo
      </div>
      <button class="btn-apply" onclick="applyConfig()">↺ Aplicar densidad</button>
    </div>
  </div>
</div>

<div class="trend-wrap">
  <div class="panel-title" style="margin-bottom:10px;">Tendencia · Nivel histórico (últimas 30 lecturas)</div>
  <div style="position:relative;height:130px;"><canvas id="trendChart" role="img" aria-label="Historial de nivel del silo">Historial de nivel.</canvas></div>
</div>

<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>
<script>
const history = {labels:[],levels:[],MAX:30};
let ws, reconnectTimer;

// ── WebSocket ──────────────────────────────────────────────────────────────
function connect(){
  const proto = location.protocol==='https:'?'wss':'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen  = ()=>setConnected(true);
  ws.onclose = ()=>{setConnected(false);reconnectTimer=setTimeout(connect,3000);};
  ws.onerror = ()=>ws.close();
  ws.onmessage= e=>{const d=JSON.parse(e.data);if(d.type==='measurement')onMeasurement(d);};
}
function setConnected(ok){document.getElementById('statusDot').classList.toggle('disconnected',!ok);}

// ── Actualizar UI ──────────────────────────────────────────────────────────
function onMeasurement(d){
  document.getElementById('ts').textContent      = d.ts;
  document.getElementById('v-nivel').textContent = d.level_m.toFixed(3);
  document.getElementById('v-pct').textContent   = d.fill_pct.toFixed(1)+'%';
  document.getElementById('v-vol').textContent   = d.volume_m3.toFixed(2);
  document.getElementById('v-masa').textContent  = d.mass_ton.toFixed(2);

  const badge = document.getElementById('zone-badge');
  if(d.zone==='hopper'){
    badge.textContent='zona tolva';badge.className='zone-badge zone-hopper';
  } else {
    badge.textContent='zona rectangular';badge.className='zone-badge zone-rect';
  }

  document.getElementById('fillbar').style.width  = d.fill_pct.toFixed(1)+'%';

  // Barra de tolva: la tolva ocupa vol_hopper/vol_total % de la barra
  const hopperPct = (d.config.vol_hopper / d.config.max_volume * 100).toFixed(1);
  const hb = document.getElementById('fillbar-hopper');
  hb.style.left  = '0%';
  hb.style.width = hopperPct + '%';

  document.getElementById('s-total').textContent   = d.plane.total_count;
  document.getElementById('s-inliers').textContent = d.plane.inlier_count;
  document.getElementById('s-rmse').textContent    = d.plane.rmse.toFixed(4)+' m';
  document.getElementById('s-a').textContent       = d.plane.a.toFixed(5);
  document.getElementById('s-b').textContent       = d.plane.b.toFixed(5);
  document.getElementById('s-maxvol').textContent  = d.config.max_volume.toFixed(2)+' m³';
  document.getElementById('cfg-dens').value        = d.config.bulk_density;

  if(d.points_flat&&d.points_flat.length>0) updateCloud(d.points_flat, d.config);

  history.labels.push(d.ts); history.levels.push(d.level_m);
  if(history.labels.length>history.MAX){history.labels.shift();history.levels.shift();}
  updateTrend(d.config.total_height);
}

async function applyConfig(){
  await fetch('/api/config',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({bulk_density:parseFloat(document.getElementById('cfg-dens').value)})});
}

// ── THREE.js ───────────────────────────────────────────────────────────────
const canvas3d  = document.getElementById('canvas3d');
const renderer  = new THREE.WebGLRenderer({canvas:canvas3d,antialias:true,alpha:true});
renderer.setPixelRatio(window.devicePixelRatio);
renderer.setClearColor(0x0d0f14,1);

const scene  = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(45,2,0.01,200);
camera.position.set(0,-14,8); camera.lookAt(0,0,3);
scene.add(new THREE.AmbientLight(0xffffff,0.8));

// Wireframe del silo (geometría real)
function buildSiloWireframe(cfg){
  const mat = new THREE.LineBasicMaterial({color:0x3a4060,linewidth:1});
  const group = new THREE.Group();

  const W = cfg.rect_width || 3.48;
  const H_rect = cfg.rect_height || 5.95;
  const H_hop  = cfg.hopper_height || 0.78;
  const W_bot  = cfg.hopper_base_bottom || 2.78;
  const H_j    = H_hop;   // Z de la unión
  const H_top  = H_j + H_rect;

  const hw = W/2, hb = W_bot/2;

  // Cuerpo rectangular — 4 aristas verticales
  [[hw,hw],[hw,-hw],[-hw,-hw],[-hw,hw]].forEach(([x,y])=>{
    const g=new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(x,y,H_j), new THREE.Vector3(x,y,H_top)]);
    group.add(new THREE.Line(g,mat));
  });
  // Cuerpo rectangular — base y techo
  [[H_j,W],[H_top,W]].forEach(([z,w])=>{
    const h=w/2;
    const pts=[new THREE.Vector3(h,h,z),new THREE.Vector3(h,-h,z),
               new THREE.Vector3(-h,-h,z),new THREE.Vector3(-h,h,z),
               new THREE.Vector3(h,h,z)];
    group.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),mat));
  });

  // Tolva — 4 aristas inclinadas
  [[hw,hw,hb,hb],[hw,-hw,hb,-hb],[-hw,-hw,-hb,-hb],[-hw,hw,-hb,hb]].forEach(([x1,y1,x2,y2])=>{
    const g=new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(x1,y1,H_j), new THREE.Vector3(x2,y2,0)]);
    group.add(new THREE.Line(g,mat));
  });
  // Tolva — base inferior
  const bpts=[new THREE.Vector3(hb,hb,0),new THREE.Vector3(hb,-hb,0),
              new THREE.Vector3(-hb,-hb,0),new THREE.Vector3(-hb,hb,0),
              new THREE.Vector3(hb,hb,0)];
  group.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(bpts),mat));

  // Sensor (punto en borde del techo)
  const sx = cfg.sensor_x||0, sy = cfg.sensor_y||1.74;
  const sg = new THREE.SphereGeometry(0.08,8,8);
  const sm = new THREE.MeshBasicMaterial({color:0x1D9E75});
  const sp = new THREE.Mesh(sg,sm);
  sp.position.set(sx,sy,H_top);
  group.add(sp);

  return group;
}

let siloWire = null;
let cloudMesh = null;

function updateCloud(flat, cfg){
  // Reconstruir wireframe si cambió config
  if(siloWire){scene.remove(siloWire);} siloWire=buildSiloWireframe(cfg); scene.add(siloWire);

  if(cloudMesh){scene.remove(cloudMesh);cloudMesh.geometry.dispose();cloudMesh.material.dispose();}
  const n=flat.length/3;
  const pos=new Float32Array(flat);
  const col=new Float32Array(n*3);
  const Htot=cfg.total_height||6.73;
  const Hhop=cfg.hopper_height||0.78;
  for(let i=0;i<n;i++){
    const z=flat[i*3+2];
    const t=Math.max(0,Math.min(1,z/Htot));
    // tolva: ámbar → rectangular: verde-azul
    if(z<Hhop){
      col[i*3]=0.94;col[i*3+1]=0.62;col[i*3+2]=0.15;
    } else {
      col[i*3]=0.11+t*(0.22-0.11);col[i*3+1]=0.62;col[i*3+2]=0.46+t*(0.87-0.46);
    }
  }
  const geo=new THREE.BufferGeometry();
  geo.setAttribute('position',new THREE.BufferAttribute(pos,3));
  geo.setAttribute('color',   new THREE.BufferAttribute(col,3));
  cloudMesh=new THREE.Points(geo,new THREE.PointsMaterial({size:0.05,vertexColors:true}));
  scene.add(cloudMesh);
}

// Órbita
let drag=false,ox=0,oy=0,sph={theta:0.5,phi:1.1,r:14};
function updCam(){
  camera.position.set(
    sph.r*Math.sin(sph.phi)*Math.sin(sph.theta),
    sph.r*Math.sin(sph.phi)*Math.cos(sph.theta),
    sph.r*Math.cos(sph.phi));
  camera.lookAt(0,0,3);
}
updCam();
canvas3d.addEventListener('mousedown',e=>{drag=true;ox=e.clientX;oy=e.clientY;canvas3d.style.cursor='grabbing';});
canvas3d.addEventListener('mousemove',e=>{if(!drag)return;sph.theta+=(e.clientX-ox)*.008;sph.phi=Math.max(.1,Math.min(Math.PI-.1,sph.phi+(e.clientY-oy)*.008));ox=e.clientX;oy=e.clientY;updCam();});
canvas3d.addEventListener('mouseup',()=>{drag=false;canvas3d.style.cursor='grab';});
canvas3d.addEventListener('mouseleave',()=>{drag=false;});
canvas3d.addEventListener('wheel',e=>{e.preventDefault();sph.r=Math.max(2,Math.min(40,sph.r*(e.deltaY>0?1.08:0.92)));updCam();},{passive:false});

function resizeRenderer(){
  const w=canvas3d.clientWidth,h=Math.round(w*.55);
  canvas3d.height=h;renderer.setSize(w,h,false);
  camera.aspect=w/h;camera.updateProjectionMatrix();
}
new ResizeObserver(resizeRenderer).observe(canvas3d);
resizeRenderer();
(function animate(){requestAnimationFrame(animate);renderer.render(scene,camera);})();

// ── Chart.js ────────────────────────────────────────────────────────────────
const tCtx=document.getElementById('trendChart').getContext('2d');
const tChart=new Chart(tCtx,{
  type:'line',
  data:{labels:[],datasets:[{label:'Nivel (m)',data:[],borderColor:'#1D9E75',
    backgroundColor:'rgba(29,158,117,.08)',pointRadius:2,pointBackgroundColor:'#1D9E75',
    tension:.3,fill:true}]},
  options:{responsive:true,maintainAspectRatio:false,animation:{duration:400},
    plugins:{legend:{display:false}},
    scales:{
      x:{ticks:{color:'#5a6280',font:{family:'Courier New',size:10},maxRotation:0,autoSkip:true,maxTicksLimit:8},grid:{color:'rgba(255,255,255,.04)'}},
      y:{ticks:{color:'#5a6280',font:{family:'Courier New',size:10}},grid:{color:'rgba(255,255,255,.04)'},beginAtZero:true}
    }}
});

function updateTrend(Htot){
  tChart.data.labels==[...history.labels];
  tChart.data.labels=[...history.labels];
  tChart.data.datasets[0].data=[...history.levels];
  tChart.options.scales.y.max=Htot;

  // Línea de referencia para la zona de unión tolva/rectangular (0.78m)
  tChart.options.plugins.annotation = undefined;
  tChart.update('none');
}

connect();
</script>
</body>
</html>"""
