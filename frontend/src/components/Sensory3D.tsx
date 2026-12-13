import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type { MapDocument, SensoryPerception } from "../lib/types";
import { buildSpaceLabels, kindCn } from "../lib/labels";
import { buildRouteVertices } from "../lib/route";
import { representativePoint } from "../lib/geometry";
import { subscribeCue, type CueEvent } from "../lib/cueBus";
import { readThemeColors, useTheme, type ThemeColors } from "../lib/theme";

/**
 * P05 三维观察者视角（S2-05）。
 *
 * 与二维同步图、空间音频严格同源：
 * - 几何全部来自 MapDocument 真实空间/墙体，不额外编造建筑结构；
 * - 观察者位置/朝向来自后端 perception.observer（空间代表点 + 朝向角）；
 * - 声源标记 = 真实连接体（门洞）位置，脉冲只由 cueBus 的真实发声事件触发，
 *   因此「听到的方向」与「看到的方向/脉冲」是同一个角度来源；
 * - 墙高仍是示意高度（无层高数据），不谎称真实尺寸。
 */

export type SensoryCameraMode = "follow" | "orbit";

interface Props {
  doc: MapDocument;
  perception: SensoryPerception;
  focusSpaceId: string | null;
  /** 候选/已核验路径经过的空间（按顺序） */
  pathSpaceIds: string[];
  /** 逐步预演当前步（-1 = 未在预演） */
  pathStepIdx?: number;
  /** 候选路径经过的连接体 id（长度 = pathSpaceIds.length - 1），用于取真实门洞锚点 */
  pathConnectorIds?: string[];
  /** 后端预演脚本给出的逐步落点（与 pathSpaceIds 一一对应），保证语音与幽灵标记同源 */
  pathPoints?: { x: number; y: number }[] | null;
  /** 当前步骤落点（脚本该步的 point）；到达步仍保留终点幽灵标记 */
  pathGhostPoint?: { x: number; y: number } | null;
  soundSpaceId: string | null;
  cameraMode: SensoryCameraMode;
  onPickSpace: (id: string) => void;
}

/** 示意墙高：按图幅对角线比例，非真实层高。 */
function schematicWallHeight(diag: number): number {
  return Math.min(Math.max(diag * 0.05, 4), 16);
}

/** 空间注记落点：与二维/后端同一套「内部代表点」，凹空间的标签不会掉到墙外。 */
function centroidOf(points: { x: number; y: number }[] | undefined) {
  return representativePoint(points ?? []);
}

/** 朝向角（0=图上上方，顺时针）→ 世界方向向量（世界 X=图 x，Z=图 y）。 */
function headingDir(deg: number): THREE.Vector3 {
  const r = (deg * Math.PI) / 180;
  return new THREE.Vector3(Math.sin(r), 0, -Math.cos(r));
}

interface SceneRefs {
  scene: THREE.Scene;
  camera: THREE.PerspectiveCamera;
  controls: OrbitControls;
  renderer: THREE.WebGLRenderer;
  diag: number;
  wallH: number;
  obsGroup: THREE.Group;
  fov: THREE.Mesh;
  ghost: THREE.Mesh;
  pathLine: THREE.Line;
  pathLineMat: THREE.LineDashedMaterial;
  /** 缺少真实门洞锚点的段落：单独一条灰色虚线，不与已锚定段共用样式 */
  pathLineUnanchored: THREE.Line;
  pathNodes: THREE.Mesh[];
  landmarks: Map<string, { pillar: THREE.Mesh; ring: THREE.Mesh; mat: THREE.MeshStandardMaterial }>;
  spaceMats: Map<string, THREE.MeshStandardMaterial>;
  labelGroup: THREE.Group;
  pulses: { ring: THREE.Mesh; mat: THREE.MeshBasicMaterial; t0: number }[];
}

export default function Sensory3D({
  doc,
  perception,
  focusSpaceId,
  pathSpaceIds,
  pathStepIdx = -1,
  pathConnectorIds = [],
  pathPoints = null,
  pathGhostPoint = null,
  soundSpaceId,
  cameraMode,
  onPickSpace,
}: Props) {
  const mountRef = useRef<HTMLDivElement>(null);
  const statusRef = useRef<HTMLDivElement>(null);
  const refsRef = useRef<SceneRefs | null>(null);
  const stateRef = useRef({ perception, pathSpaceIds, pathStepIdx, focusSpaceId, soundSpaceId, cameraMode });
  stateRef.current = { perception, pathSpaceIds, pathStepIdx, focusSpaceId, soundSpaceId, cameraMode };
  const [ready, setReady] = useState(false);
  const [theme] = useTheme();

  const spaceLabels = useMemo(() => buildSpaceLabels(doc.spaces), [doc]);

  /* ---------------- 场景构建：只在地图切换时重建 ---------------- */
  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    const tc = readThemeColors();

    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const s of doc.spaces) {
      for (const p of s.geometry.points ?? []) {
        minX = Math.min(minX, p.x);
        minY = Math.min(minY, p.y);
        maxX = Math.max(maxX, p.x);
        maxY = Math.max(maxY, p.y);
      }
    }
    if (!Number.isFinite(minX)) return;
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const diag = Math.max(Math.hypot(maxX - minX, maxY - minY), 10);
    const wallH = schematicWallHeight(diag);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(tc.sceneBg);
    scene.fog = new THREE.Fog(tc.sceneBg, diag * 1.6, diag * 4.2);

    const camera = new THREE.PerspectiveCamera(52, 1, 0.5, diag * 12);
    camera.position.set(cx, wallH * 4, cy + diag * 0.5);

    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.15;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    mount.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.1;
    controls.target.set(cx, wallH * 0.3, cy);
    controls.maxPolarAngle = Math.PI * 0.495;
    controls.minDistance = diag * 0.05;
    controls.maxDistance = diag * 3;

    scene.add(new THREE.HemisphereLight(0xbcd4ff, 0x080e18, 0.7));
    const key = new THREE.DirectionalLight(0xfff3e0, 1.5);
    key.position.set(cx + diag * 0.6, diag * 0.9, cy - diag * 0.5);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    const sc = key.shadow.camera;
    sc.left = -diag;
    sc.right = diag;
    sc.top = diag;
    sc.bottom = -diag;
    sc.far = diag * 4;
    key.shadow.bias = -0.0012;
    scene.add(key);
    const fill = new THREE.DirectionalLight(0x6ea8ff, 0.45);
    /* Object3D.position 是只读访问器，必须用 .set() 写入，不能整体赋值。 */
    fill.position.set(cx - diag * 0.5, diag * 0.5, cy + diag * 0.7);
    scene.add(fill);

    const disposables: (THREE.BufferGeometry | THREE.Material | THREE.Texture)[] = [];
    const track = (...items: (THREE.BufferGeometry | THREE.Material | THREE.Texture)[]) =>
      disposables.push(...items);

    // 地面
    const gGeo = new THREE.PlaneGeometry(diag * 3.2, diag * 3.2);
    const gMat = new THREE.MeshStandardMaterial({ color: new THREE.Color(tc.ground), roughness: 0.95, metalness: 0.15 });
    const ground = new THREE.Mesh(gGeo, gMat);
    ground.rotation.x = -Math.PI / 2;
    ground.position.set(cx, -0.6, cy);
    ground.receiveShadow = true;
    scene.add(ground);
    track(gGeo, gMat);

    const pickables: THREE.Object3D[] = [];
    const spaceMats = new Map<string, THREE.MeshStandardMaterial>();

    // 空间地板（真实多边形）
    for (const s of doc.spaces) {
      const pts = s.geometry.points ?? [];
      if (pts.length < 3) continue;
      const shape = new THREE.Shape();
      pts.forEach((p, i) => (i === 0 ? shape.moveTo(p.x, -p.y) : shape.lineTo(p.x, -p.y)));
      shape.closePath();
      const geo = new THREE.ShapeGeometry(shape);
      const polished = s.kind === "corridor" || s.kind === "entrance_hall";
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(polished ? tc.floorPolished : tc.floor),
        roughness: polished ? 0.3 : 0.85,
        metalness: polished ? 0.25 : 0.05,
        transparent: true,
        opacity: 0.92,
        side: THREE.DoubleSide,
      });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.rotation.x = -Math.PI / 2;
      mesh.position.y = 0;
      mesh.receiveShadow = true;
      mesh.userData = { type: "space", id: s.id };
      scene.add(mesh);
      pickables.push(mesh);
      spaceMats.set(s.id, mat);
      track(geo, mat);
    }

    // 墙体（真实墙段，开口处留真实缺口）
    const wallMat = new THREE.MeshStandardMaterial({ color: new THREE.Color(tc.wall), roughness: 0.55, metalness: 0.08 });
    track(wallMat);
    for (const w of doc.walls) {
      const pts = w.geometry.points ?? [];
      if (pts.length < 2) continue;
      const a = pts[0];
      const b = pts[pts.length - 1];
      const len = Math.hypot(b.x - a.x, b.y - a.y);
      if (len < 0.5) continue;
      const t = Math.max(diag * 0.006, 1);
      const geo = new THREE.BoxGeometry(len, wallH, t);
      const m = new THREE.Mesh(geo, wallMat);
      m.position.set((a.x + b.x) / 2, wallH / 2, (a.y + b.y) / 2);
      m.rotation.y = -Math.atan2(b.y - a.y, b.x - a.x);
      m.castShadow = true;
      m.receiveShadow = true;
      scene.add(m);
      track(geo);
    }

    // 声源标记：真实连接体（门洞）位置上的发光柱 + 地面环
    const landmarks = new Map<
      string,
      { pillar: THREE.Mesh; ring: THREE.Mesh; mat: THREE.MeshStandardMaterial }
    >();
    for (const l of perception.landmarks) {
      const verified = l.connection_state === "verified";
      const color = new THREE.Color(verified ? tc.ok : l.movable ? tc.warn : tc.impassable);
      const mat = new THREE.MeshStandardMaterial({
        color,
        emissive: color,
        emissiveIntensity: 0.55,
        roughness: 0.4,
        transparent: true,
        opacity: verified ? 0.95 : 0.75,
      });
      const geo = new THREE.CylinderGeometry(diag * 0.006, diag * 0.006, wallH * 1.5, 12);
      const pillar = new THREE.Mesh(geo, mat);
      pillar.position.set(l.position.x, wallH * 0.75, l.position.y);
      pillar.userData = { type: "space", id: l.space_id };
      scene.add(pillar);
      pickables.push(pillar);
      const rGeo = new THREE.RingGeometry(diag * 0.012, diag * 0.018, 28);
      const rMat = new THREE.MeshBasicMaterial({
        color,
        side: THREE.DoubleSide,
        transparent: true,
        opacity: 0.85,
      });
      const ring = new THREE.Mesh(rGeo, rMat);
      ring.rotation.x = -Math.PI / 2;
      ring.position.set(l.position.x, 0.12, l.position.y);
      scene.add(ring);
      landmarks.set(l.connector_id, { pillar, ring, mat });
      track(geo, mat, rGeo, rMat);
    }

    // 观察者：立式箭头 + 视场扇形（与二维同一 ±60° 口径）
    const obsGroup = new THREE.Group();
    const oGeo = new THREE.ConeGeometry(diag * 0.011, wallH * 0.5, 4);
    const oMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(tc.accent),
      emissive: new THREE.Color(tc.accent).multiplyScalar(0.5),
      emissiveIntensity: 0.9,
      roughness: 0.35,
    });
    const cone = new THREE.Mesh(oGeo, oMat);
    cone.position.y = wallH * 0.25;
    cone.rotation.x = Math.PI / 2; // 让锥尖指向水平前方
    const obsPivot = new THREE.Group();
    obsPivot.add(cone);
    obsGroup.add(obsPivot);
    const fanGeo = new THREE.CircleGeometry(diag * 0.11, 40, Math.PI / 2 - Math.PI / 3, (Math.PI / 3) * 2);
    const fanMat = new THREE.MeshBasicMaterial({
      color: new THREE.Color(tc.accent),
      transparent: true,
      opacity: 0.13,
      side: THREE.DoubleSide,
      depthWrite: false,
    });
    const fov = new THREE.Mesh(fanGeo, fanMat);
    fov.rotation.x = -Math.PI / 2;
    fov.position.y = 0.2;
    obsGroup.add(fov);
    scene.add(obsGroup);
    track(oGeo, oMat, fanGeo, fanMat);

    // 预演幽灵标记
    const ghGeo = new THREE.SphereGeometry(diag * 0.014, 20, 16);
    const ghMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(tc.onpath),
      emissive: new THREE.Color(tc.onpath).multiplyScalar(0.4),
      emissiveIntensity: 0.8,
      transparent: true,
      opacity: 0.8,
    });
    const ghost = new THREE.Mesh(ghGeo, ghMat);
    ghost.position.set(cx, wallH * 0.35, cy);
    ghost.visible = false;
    scene.add(ghost);
    track(ghGeo, ghMat);

    // 候选路径：真实门洞锚点 + 虚线，明确标注为「候选」而非真实轨迹。
    // 缺少门洞锚点的段落（两端都只是空间内部代表点）单独用灰色弱虚线，
    // 避免「两点都在房间里」被误读成「这条连线走得通」。
    const pathLineGeo = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(cx, 0.3, cy),
      new THREE.Vector3(cx, 0.3, cy),
    ]);
    const pathLineMat = new THREE.LineDashedMaterial({
      color: new THREE.Color(tc.onpath),
      dashSize: diag * 0.02,
      gapSize: diag * 0.014,
      transparent: true,
      opacity: 0.85,
    });
    const pathLine = new THREE.LineSegments(pathLineGeo, pathLineMat);
    pathLine.visible = false;
    scene.add(pathLine);
    track(pathLineGeo, pathLineMat);

    const unanchoredGeo = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(cx, 0.3, cy),
      new THREE.Vector3(cx, 0.3, cy),
    ]);
    const unanchoredMat = new THREE.LineDashedMaterial({
      color: new THREE.Color(tc.unknown),
      dashSize: diag * 0.006,
      gapSize: diag * 0.024,
      transparent: true,
      opacity: 0.55,
    });
    const pathLineUnanchored = new THREE.LineSegments(unanchoredGeo, unanchoredMat);
    pathLineUnanchored.visible = false;
    scene.add(pathLineUnanchored);
    track(unanchoredGeo, unanchoredMat);

    const pathNodes: THREE.Mesh[] = [];
    const pnGeo = new THREE.SphereGeometry(diag * 0.008, 14, 12);
    const pnMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(tc.onpath), transparent: true, opacity: 0.7 });
    track(pnGeo, pnMat);
    for (let i = 0; i < 24; i += 1) {
      const m = new THREE.Mesh(pnGeo, pnMat);
      m.visible = false;
      scene.add(m);
      pathNodes.push(m);
    }

    // 注记：可读名称，始终朝向相机。
    // S2-06 复验：三维标签不得长成「巨幅牌子」压住空间与门洞，
    // 因此尺寸在每帧按相机距离换算成固定屏幕高度，并设世界尺寸硬上限。
    const labelGroup = new THREE.Group();
    scene.add(labelGroup);
    for (const s of doc.spaces) {
      const c = centroidOf(s.geometry.points);
      const sp = makeLabel(spaceLabels[s.id] ?? s.id, kindCn(s.kind), tc);
      sp.position.set(c.x, wallH * 1.25, c.y);
      sp.userData.spaceId = s.id;
      labelGroup.add(sp);
      track(sp.material.map as THREE.Texture, sp.material);
    }

    refsRef.current = {
      scene,
      camera,
      controls,
      renderer,
      diag,
      wallH,
      obsGroup,
      fov,
      ghost,
      pathLine,
      pathLineMat,
      pathLineUnanchored,
      pathNodes,
      landmarks,
      spaceMats,
      labelGroup,
      pulses: [],
    };
    setReady(true);

    const resize = () => {
      const w = mount.clientWidth;
      const h = mount.clientHeight;
      renderer.setSize(w, h, false);
      camera.aspect = w / Math.max(h, 1);
      camera.updateProjectionMatrix();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

    // 拾取
    const ray = new THREE.Raycaster();
    const ndc = new THREE.Vector2();
    let downAt = { x: 0, y: 0 };
    const pick = (ev: PointerEvent) => {
      const rect = renderer.domElement.getBoundingClientRect();
      ndc.set(
        ((ev.clientX - rect.left) / rect.width) * 2 - 1,
        -((ev.clientY - rect.top) / rect.height) * 2 + 1,
      );
      ray.setFromCamera(ndc, camera);
      const hit = ray.intersectObjects(pickables, true)[0];
      let o: THREE.Object3D | null = hit?.object ?? null;
      while (o && !o.userData.id) o = o.parent;
      return o;
    };
    const el = renderer.domElement;
    const onDown = (ev: PointerEvent) => {
      downAt = { x: ev.clientX, y: ev.clientY };
    };
    const onUp = (ev: PointerEvent) => {
      if (Math.hypot(ev.clientX - downAt.x, ev.clientY - downAt.y) > 5) return;
      const o = pick(ev);
      if (o?.userData.id) onPickSpace(String(o.userData.id));
    };
    const onMove = (ev: PointerEvent) => {
      const o = pick(ev);
      const id = o?.userData.id ? String(o.userData.id) : null;
      if (statusRef.current) {
        statusRef.current.textContent = id
          ? `悬停：${spaceLabels[id] ?? id}`
          : "拖动旋转 · 滚轮缩放";
      }
    };
    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointermove", onMove);

    // 真实发声事件 → 声源柱脉冲 + 地面扩散环（与二维波纹、音频同一事件源）
    const offCue = subscribeCue((e: CueEvent) => {
      const R = refsRef.current;
      if (!R) return;
      const st = stateRef.current;
      const lm =
        (e.subjectId && R.landmarks.get(e.subjectId)) ||
        R.landmarks.get(
          st.perception.landmarks.find(
            (l) => l.space_id === e.subjectId || l.connector_id === e.subjectId,
          )?.connector_id ?? "",
        );
      let x: number;
      let y: number;
      if (lm) {
        x = lm.pillar.position.x;
        y = lm.pillar.position.z;
        lm.mat.emissiveIntensity = 3.2;
      } else {
        const o = st.perception.observer;
        const dir = headingDir(o.heading_deg + e.relativeDeg);
        x = o.centroid.x + dir.x * R.diag * 0.1;
        y = o.centroid.y + dir.z * R.diag * 0.1;
      }
      const color = new THREE.Color(e.blocked ? tc.err : e.verified ? tc.ok : tc.warn);
      const geo = new THREE.RingGeometry(R.diag * 0.012, R.diag * 0.017, 32);
      const mat = new THREE.MeshBasicMaterial({
        color,
        side: THREE.DoubleSide,
        transparent: true,
        opacity: 0.9,
        depthWrite: false,
      });
      const ring = new THREE.Mesh(geo, mat);
      ring.rotation.x = -Math.PI / 2;
      ring.position.set(x, 0.22, y);
      R.scene.add(ring);
      R.pulses.push({ ring, mat, t0: performance.now() });
    });

    let raf = 0;
    const tmp = new THREE.Vector3();
    const animate = () => {
      raf = requestAnimationFrame(animate);
      const R = refsRef.current;
      if (!R) return;
      const st = stateRef.current;
      const o = st.perception.observer;
      const dir = headingDir(o.heading_deg);

      // 跟随视角：相机在观察者后上方，随朝向一起转
      if (st.cameraMode === "follow") {
        const back = R.diag * 0.16;
        tmp.copy(R.obsGroup.position).addScaledVector(dir, -back);
        tmp.y = R.wallH * 2.1;
        R.camera.position.lerp(tmp, 0.12);
        R.controls.target.lerp(
          new THREE.Vector3(R.obsGroup.position.x, R.wallH * 0.35, R.obsGroup.position.z),
          0.16,
        );
      }
      R.controls.update();

      // 声源柱衰减回常态
      for (const { mat } of R.landmarks.values()) {
        if (mat.emissiveIntensity > 0.55) mat.emissiveIntensity += (0.55 - mat.emissiveIntensity) * 0.06;
      }
      // 扩散环
      const now = performance.now();
      for (let i = R.pulses.length - 1; i >= 0; i -= 1) {
        const p = R.pulses[i];
        const k = (now - p.t0) / 1200;
        if (k >= 1) {
          R.scene.remove(p.ring);
          p.ring.geometry.dispose();
          p.mat.dispose();
          R.pulses.splice(i, 1);
        } else {
          p.ring.scale.setScalar(1 + k * 4.5);
          p.mat.opacity = 0.9 * (1 - k);
        }
      }
      // 标签：按相机距离换算成固定屏幕高度（不再随图幅放大成巨幅牌子），
      // 远处标签淡出，避免遮挡空间与门洞；跟随/环绕/转向下尺寸一致。
      const vh = R.renderer.domElement.clientHeight || 640;
      const k = Math.tan(((R.camera.fov * Math.PI) / 180) / 2);
      R.labelGroup.children.forEach((obj) => {
        const sp = obj as THREE.Sprite;
        sp.quaternion.copy(R.camera.quaternion);
        const dist = Math.max(R.camera.position.distanceTo(sp.position), 1);
        const worldPerPixel = (2 * k * dist) / vh;
        const worldH = Math.min(Math.max(worldPerPixel * LABEL_SCREEN_PX, R.diag * 0.004), R.diag * 0.02);
        sp.scale.set(worldH * sp.userData.aspect, worldH, 1);
        const fade = 1 - (dist - R.diag * 0.55) / (R.diag * 0.5);
        sp.material.opacity = Math.min(1, Math.max(0.12, fade));
      });
      R.renderer.render(R.scene, R.camera);
    };
    animate();

    return () => {
      cancelAnimationFrame(raf);
      offCue();
      ro.disconnect();
      el.removeEventListener("pointerdown", onDown);
      el.removeEventListener("pointerup", onUp);
      el.removeEventListener("pointermove", onMove);
      controls.dispose();
      refsRef.current?.pulses.forEach((p) => {
        refsRef.current?.scene.remove(p.ring);
        p.ring.geometry.dispose();
        p.mat.dispose();
      });
      disposables.forEach((d) => d.dispose());
      renderer.dispose();
      if (el.parentElement === mount) mount.removeChild(el);
      refsRef.current = null;
      setReady(false);
    };
    // 观察者/路径/声源在下面的 effect 里按帧外更新；场景随地图或主题重建
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc, theme]);

  /* ---------------- 每帧外的状态同步 ---------------- */
  useEffect(() => {
    const R = refsRef.current;
    if (!R || !ready) return;
    const o = perception.observer;

    R.obsGroup.position.set(o.centroid.x, 0, o.centroid.y);
    R.obsGroup.rotation.y = (o.heading_deg * Math.PI) / 180;

    for (const [id, lm] of R.landmarks) {
      const data = perception.landmarks.find((l) => l.connector_id === id);
      const active = data && (soundSpaceId === data.space_id || focusSpaceId === data.space_id);
      lm.ring.scale.setScalar(active ? 1.7 : 1);
      lm.mat.opacity = data ? (data.movable ? (active ? 1 : 0.78) : 0.5) : 0.6;
    }

    for (const [id, mat] of R.spaceMats) {
      const here = id === o.space_id;
      const focus = id === focusSpaceId;
      const onPath = pathSpaceIds.includes(id);
      const tc = readThemeColors();
      const base = new THREE.Color(tc.floor);
      const target = here
        ? new THREE.Color(tc.accent).lerp(base, 0.55)
        : focus
          ? new THREE.Color(tc.accent)
          : onPath
            ? new THREE.Color(tc.ok).lerp(base, 0.7)
            : id === soundSpaceId
              ? new THREE.Color(tc.warn).lerp(base, 0.75)
              : base;
      mat.color.copy(target);
      mat.emissive.copy(here || focus ? new THREE.Color(tc.accent) : new THREE.Color(0x000000));
      mat.emissiveIntensity = here || focus ? 0.45 : 0;
    }

    // 候选路径：真实门洞锚点 + 虚线，明确标注为「候选」而非真实轨迹
    const { pts: routePts, segments } = buildRouteVertices(
      doc,
      pathSpaceIds,
      pathConnectorIds,
      pathPoints,
    );
    const v = (p: { x: number; y: number }) => new THREE.Vector3(p.x, 0.3, p.y);
    const anchoredPairs = segments.filter((s) => s.anchored).flatMap((s) => [v(s.a), v(s.b)]);
    const unanchoredPairs = segments.filter((s) => !s.anchored).flatMap((s) => [v(s.a), v(s.b)]);
    if (anchoredPairs.length >= 2) {
      R.pathLine.geometry.setFromPoints(anchoredPairs);
      R.pathLine.computeLineDistances();
      R.pathLine.visible = true;
    } else {
      R.pathLine.visible = false;
    }
    if (unanchoredPairs.length >= 2) {
      R.pathLineUnanchored.geometry.setFromPoints(unanchoredPairs);
      R.pathLineUnanchored.computeLineDistances();
      R.pathLineUnanchored.visible = true;
    } else {
      R.pathLineUnanchored.visible = false;
    }
    const spacePts = routePts.filter((p) => p.isSpace);
    const lastIdx = Math.max(0, spacePts.length - 1);
    R.pathNodes.forEach((m, i) => {
      const p = spacePts[i];
      if (!p) {
        m.visible = false;
        return;
      }
      m.visible = true;
      m.position.set(p.x, 0.35, p.y);
      m.scale.setScalar(i === Math.min(pathStepIdx, lastIdx) && pathStepIdx >= 0 ? 2.1 : 1);
    });
    // 当前步骤落点：优先用脚本该步的 point（到达步也有），二维/三维/语音同源。
    const ghostP = pathGhostPoint ?? (pathStepIdx >= 0 ? spacePts[Math.min(pathStepIdx, lastIdx)] : null);
    if (ghostP) {
      R.ghost.position.set(ghostP.x, R.wallH * 0.35, ghostP.y);
      R.ghost.visible = true;
    } else {
      R.ghost.visible = false;
    }
  }, [ready, perception, focusSpaceId, soundSpaceId, pathSpaceIds, pathConnectorIds, pathPoints, pathGhostPoint, pathStepIdx, doc, theme]);

  return (
    <div className="sens3d-wrap">
      <div ref={mountRef} className="sens3d-canvas" />
      <div className="sens3d-hint muted" ref={statusRef}>
        拖动旋转 · 滚轮缩放
      </div>
      <div className="sens3d-legend muted">
        <span>
          <i className="lg3 obs" />
          观察者与可听视场
        </span>
        <span>
          <i className="lg3 snd-ok" />
          已核验通行
        </span>
        <span>
          <i className="lg3 cand" />
          候选连接（未核验）
        </span>
        <span>
          <i className="lg3 snd-no" />
          不可移动
        </span>
        <span>
          <i className="lg3 cand" />
         有图纸门洞位置 · 连接未核验（琥珀短划线）
        </span>
        <span>
          <i className="lg3 cand-unanchored" />
          无门洞位置 · 仅表示顺序（灰色点划线），不代表可通行
        </span>
        <span className="legend-note">墙高为示意，非真实层高</span>
      </div>
    </div>
  );
}

/** 三维标签的目标屏幕高度（CSS 像素），与图幅大小无关。 */
const LABEL_SCREEN_PX = 22;

function makeLabel(text: string, sub: string, tc: ThemeColors): THREE.Sprite {
  const cv = document.createElement("canvas");
  const scale = 3;
  const c0 = cv.getContext("2d")!;
  c0.font = `600 ${14 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
  const w1 = c0.measureText(text).width;
  c0.font = `400 ${10 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
  const w2 = sub ? c0.measureText(sub).width : 0;
  cv.width = Math.ceil(Math.max(w1, w2) + 22 * scale);
  cv.height = Math.ceil((sub ? 38 : 24) * scale);

  const c = cv.getContext("2d")!;
  c.fillStyle = tc.labelBg;
  c.strokeStyle = tc.labelBorder;
  c.lineWidth = 1.6 * scale;
  c.fillRect(0, 0, cv.width, cv.height);
  c.strokeRect(0.8 * scale, 0.8 * scale, cv.width - 1.6 * scale, cv.height - 1.6 * scale);
  c.textAlign = "center";
  c.textBaseline = "middle";
  c.fillStyle = tc.labelText;
  c.font = `600 ${14 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
  c.fillText(text, cv.width / 2, (sub ? 14 : 12) * scale);
  if (sub) {
    c.fillStyle = tc.labelSub;
    c.font = `400 ${10 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
    c.fillText(sub, cv.width / 2, 27 * scale);
  }
  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: false });
  const sp = new THREE.Sprite(mat);
  // 世界尺寸由每帧按相机距离决定，这里只记录宽高比并给一个安全的初始值。
  sp.userData.aspect = cv.width / cv.height;
  sp.scale.set(sp.userData.aspect, 1, 1);
  sp.renderOrder = 10;
  return sp;
}
