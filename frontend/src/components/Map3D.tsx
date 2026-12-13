import { useEffect, useMemo, useRef } from "react";
import { readThemeColors, useTheme, type ThemeColors } from "../lib/theme";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type { MapDocument, Opening, Point, Selection, Wall } from "../lib/types";
import {
  assignSpaceColors,
  centroid,
  contentBBox,
  decomposeWallFaces,
  openingBelongsToWall,
  openingOnWall,
} from "../lib/geometry";
import { buildSpaceLabels, kindCn, shortId } from "../lib/labels";
import { CONNECTOR_STATE_COLORS_3D, connectorDisplayState } from "../lib/connector";

interface Props {
  doc: MapDocument | null;
  selection: Selection | null;
  onSelect: (s: Selection | null) => void;
}

/** 三维墙高为「示意高度」：按图幅对角线比例推导，不是真实层高（无比例尺时不得谎称真实尺寸）。 */
function schematicWallHeight(diag: number): number {
  return Math.min(Math.max(diag * 0.055, 4), 18);
}

const FACILITY_COLORS: Record<string, number> = {
  elevator: 0xf2c14e,
  stair: 0xff9f43,
  ramp: 0x00e5ff,
  toilet: 0x4dd0e1,
  accessible_toilet: 0x00e676,
  service_desk: 0x69a7ff,
  entrance: 0x22c55e,
  exit: 0x94a3b8,
  seat: 0x8b9dc3,
};

interface OpeningPlace {
  x: number;
  y: number;
  /** 绕 Y 轴旋转角，使构件与墙平行 */
  rotY: number;
  width: number;
}

/** 把开口投影到其所属墙的中线上，得到三维世界坐标。 */
function placeOpening(op: Opening, walls: Wall[], fallback: Point | null): OpeningPlace | null {
  const wall =
    walls.find((w) => w.id === op.wall_id) ?? walls.find((w) => openingBelongsToWall(op, w)) ?? null;
  if (!wall) {
    if (!fallback) return null;
    const c = centroid(op.geometry.points);
    return { x: c.x, y: c.y, rotY: 0, width: 0 };
  }
  const ow = openingOnWall(op, wall);
  const mid = (ow.lo + ow.hi) / 2;
  const p: Point = ow.axis === "H" ? { x: mid, y: ow.cross } : { x: ow.cross, y: mid };
  return { x: p.x, y: p.y, rotY: ow.axis === "H" ? 0 : -Math.PI / 2, width: Math.max(ow.hi - ow.lo, 1) };
}

export default function Map3D({ doc, selection, onSelect }: Props) {
  const mountRef = useRef<HTMLDivElement>(null);
  const statusRef = useRef<HTMLDivElement>(null);
  const focusRef = useRef<(id: string) => void>(() => {});
  const highlightRef = useRef<{ spaceId: string | null; connectorId: string | null }>({
    spaceId: null,
    connectorId: null,
  });
  /** 主题变化时重建场景（three.js 场景色不是 DOM，无法用 CSS 变量自动反转）。 */
  const [theme] = useTheme();

  const spaceColors = useMemo(() => (doc ? assignSpaceColors(doc.spaces) : {}), [doc]);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount || !doc) return;

    const tc = readThemeColors();

    const b = contentBBox(doc);
    const cx = (b.minX + b.maxX) / 2;
    const cy = (b.minY + b.maxY) / 2;
    const spanX = Math.max(b.maxX - b.minX, 1);
    const spanY = Math.max(b.maxY - b.minY, 1);
    const diag = Math.hypot(spanX, spanY);
    const wallH = schematicWallHeight(diag);
    const wallT = Math.max(diag * 0.007, 1);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(tc.sceneBg);
    scene.fog = new THREE.Fog(tc.sceneBg, diag * 2.4, diag * 5.5);

    const camera = new THREE.PerspectiveCamera(42, 1, 0.1, diag * 14);
    // 默认相机：较低俯仰的三分之四视角，墙体遮挡更少、空间纵深更强
    const dist = Math.max(spanX, spanY) * 1.28;
    camera.position.set(cx + dist * 0.42, dist * 0.58, cy + dist * 0.72);

    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    // 电影级色调映射：压住高光、抬升中间调，避免金属墙面过曝发灰
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.12;
    mount.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.target.set(cx, wallH * 0.2, cy);
    controls.maxPolarAngle = Math.PI * 0.492;
    controls.minDistance = diag * 0.12;
    controls.maxDistance = diag * 5;

    // 光照：半球光给环境层次，主平行光投影，反向补光避免暗面死黑，轮廓光分离墙体与背景
    scene.add(new THREE.HemisphereLight(0xbcd4ff, 0x0a1220, 0.75));
    const key = new THREE.DirectionalLight(0xfff4e2, 1.75);
    key.position.set(cx + diag * 0.75, diag * 0.95, cy - diag * 0.4);
    key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048);
    const sc = key.shadow.camera;
    sc.left = -diag;
    sc.right = diag;
    sc.top = diag;
    sc.bottom = -diag;
    sc.near = 1;
    sc.far = diag * 4;
    key.shadow.bias = -0.0009;
    scene.add(key);
    const fill = new THREE.DirectionalLight(0x6ea8ff, 0.45);
    fill.position.set(cx - diag * 0.6, diag * 0.55, cy + diag * 0.8);
    scene.add(fill);
    // 轮廓光：从相机后方斜上方打，让墙体顶缘与背景雾分开，增强空间层次
    const rim = new THREE.DirectionalLight(0x8ad0ff, 0.55);
    rim.position.set(cx - diag * 0.25, diag * 1.15, cy + diag * 1.1);
    scene.add(rim);
    // 室内补光：无真实层高数据，用低位面光保证房间地板可读（不改变几何真实性）
    const bounce = new THREE.DirectionalLight(0xffe9c9, 0.25);
    bounce.position.set(cx, diag * 0.12, cy + diag * 0.3);
    scene.add(bounce);

    const disposables: (THREE.BufferGeometry | THREE.Material | THREE.Texture)[] = [];
    const track = (...items: (THREE.BufferGeometry | THREE.Material | THREE.Texture)[]) => {
      disposables.push(...items);
    };

    // ---- 地面：接收阴影，避免建筑漂浮 ----
    const groundGeo = new THREE.PlaneGeometry(diag * 4, diag * 4);
    const groundMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(tc.ground),
      roughness: 0.92,
      metalness: 0.18,
    });
    const ground = new THREE.Mesh(groundGeo, groundMat);
    ground.rotation.x = -Math.PI / 2;
    ground.position.set(cx, -0.8, cy);
    ground.receiveShadow = true;
    scene.add(ground);
    track(groundGeo, groundMat);

    const grid = new THREE.GridHelper(
      diag * 2.2,
      Math.max(12, Math.round(diag / 12)),
      new THREE.Color(tc.gridA).getHex(),
      new THREE.Color(tc.gridB).getHex()
    );
    grid.position.set(cx, -0.75, cy);
    scene.add(grid);

    const pickables: THREE.Object3D[] = [];
    const spaceMeshes = new Map<string, THREE.Mesh>();
    const spaceOutlines = new Map<string, THREE.Line>();
    const connMarkers = new Map<string, THREE.Object3D>();

    // ---- 房间地板：独立实例配色，提升区分度 ----
    for (const s of doc.spaces) {
      const pts = s.geometry.points;
      if (pts.length < 3) continue;
      const shape = new THREE.Shape();
      // 图像坐标 y 向下，绕 X 轴 -90° 后局部 y 映射到世界 -z，故此处取 -y 才能与墙体对齐
      pts.forEach((p, i) =>
        i === 0 ? shape.moveTo(p.x, -p.y) : shape.lineTo(p.x, -p.y)
      );
      shape.closePath();
      const geo = new THREE.ShapeGeometry(shape);
      const hex = spaceColors[s.id] ?? "#334155";
      // 材质按类别分化：走廊/门厅等通行空间做磨光地面（低粗糙度、微反射），
      // 房间保持哑光，形成「可走的地面 vs 使用的房间」的视觉层次
      const polished = s.kind === "corridor" || s.kind === "entrance_hall" || s.kind === "elevator";
      const mat = new THREE.MeshPhysicalMaterial({
        color: new THREE.Color(hex),
        roughness: polished ? 0.28 : 0.78,
        metalness: polished ? 0.22 : 0.04,
        clearcoat: polished ? 0.55 : 0.1,
        clearcoatRoughness: polished ? 0.25 : 0.7,
        transparent: true,
        opacity: 0.96,
        side: THREE.DoubleSide,
      });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.rotation.x = -Math.PI / 2;
      mesh.position.y = 0.02;
      mesh.receiveShadow = true;
      mesh.userData = { type: "space", id: s.id };
      scene.add(mesh);
      pickables.push(mesh);
      spaceMeshes.set(s.id, mesh);
      track(geo, mat);

      const lineGeo = new THREE.BufferGeometry().setFromPoints(
        pts
          .map((p) => new THREE.Vector3(p.x, 0, p.y))
          .concat(new THREE.Vector3(pts[0].x, 0, pts[0].y))
      );
      const lineMat = new THREE.LineBasicMaterial({
        color: new THREE.Color(tc.outline),
        transparent: true,
        opacity: 0.45,
      });
      const outline = new THREE.Line(lineGeo, lineMat);
      outline.position.y = 0.08;
      scene.add(outline);
      spaceOutlines.set(s.id, outline);
      track(lineGeo, lineMat);
    }

    // ---- 墙体：沿墙切段，开口处是真实缺口 ----
    // 双面材质：侧面哑光石灰、顶面受光更亮，俯视时能读出墙体轮廓走向
    const solidMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color(tc.wall),
      roughness: 0.52,
      metalness: 0.1,
      clearcoat: 0.25,
      clearcoatRoughness: 0.6,
    });
    const glassMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color(tc.glass),
      emissive: new THREE.Color(tc.glass).multiplyScalar(0.18),
      roughness: 0.08,
      metalness: 0.1,
      transparent: true,
      opacity: 0.42,
    });
    track(solidMat, glassMat);

    for (const w of doc.walls) {
      for (const f of decomposeWallFaces(w, doc.openings)) {
        const len = f.hi - f.lo;
        if (len < 0.05) continue;
        const mid = (f.lo + f.hi) / 2;
        // 每段用自己的墙带轴向：连通分隔带不再被整墙包围盒拉成几百单位厚
        const pos: Point = f.axis === "H" ? { x: mid, y: f.cross } : { x: f.cross, y: mid };
        const rotY = f.axis === "H" ? 0 : -Math.PI / 2;
        const t = Math.max(f.thickness, wallT * 0.8);

        if (f.kind === "solid") {
          const geo = new THREE.BoxGeometry(len, wallH, t);
          const m = new THREE.Mesh(geo, solidMat);
          m.position.set(pos.x, wallH / 2, pos.y);
          m.rotation.y = rotY;
          m.castShadow = true;
          m.receiveShadow = true;
          scene.add(m);
          track(geo);
          continue;
        }

        const op = doc.openings.find((o) => o.id === f.openingId);
        if (!op) continue;

        if (op.kind === "window") {
          // 窗：下窗台实墙 + 玻璃带 + 上过梁（玻璃不可通行）
          const sillH = wallH * 0.34;
          const headH = wallH * 0.2;
          const gh = Math.max(wallH - sillH - headH, 0.5);
          const g1 = new THREE.BoxGeometry(len, sillH, t);
          const s1 = new THREE.Mesh(g1, solidMat);
          s1.position.set(pos.x, sillH / 2, pos.y);
          s1.rotation.y = rotY;
          s1.castShadow = true;
          s1.receiveShadow = true;
          const g2 = new THREE.BoxGeometry(len, headH, t);
          const s2 = new THREE.Mesh(g2, solidMat);
          s2.position.set(pos.x, wallH - headH / 2, pos.y);
          s2.rotation.y = rotY;
          s2.castShadow = true;
          const g3 = new THREE.BoxGeometry(len, gh, t * 0.4);
          const gl = new THREE.Mesh(g3, glassMat);
          gl.position.set(pos.x, sillH + gh / 2, pos.y);
          gl.rotation.y = rotY;
          scene.add(s1, s2, gl);
          track(g1, g2, g3);
        } else if (op.kind === "door" || op.kind === "opening") {
          // 门 / 通行开口：落地缺口 + 过梁 + 打开的门扇
          const openH = wallH * 0.72;
          const headH = Math.max(wallH - openH, 0.4);
          const g1 = new THREE.BoxGeometry(len, headH, t);
          const s1 = new THREE.Mesh(g1, solidMat);
          s1.position.set(pos.x, wallH - headH / 2, pos.y);
          s1.rotation.y = rotY;
          s1.castShadow = true;
          s1.receiveShadow = true;
          scene.add(s1);
          track(g1);

          const leafLen = Math.min(len * 0.9, wallH * 0.6);
          const lg = new THREE.BoxGeometry(leafLen, openH * 0.95, Math.max(t * 0.3, 0.2));
          const verified = op.verification === "verified" || op.verification === "manual";
          const lm = new THREE.MeshStandardMaterial({
            color: verified ? 0xf59e0b : 0xfbbf24,
            roughness: 0.5,
            transparent: true,
            opacity: verified ? 0.95 : 0.5,
          });
          const leaf = new THREE.Mesh(lg, lm);
          leaf.geometry.translate(leafLen / 2, 0, 0);
          const hinge: Point = f.axis === "H" ? { x: pos.x - len / 2, y: pos.y } : { x: pos.x, y: pos.y - len / 2 };
          leaf.position.set(hinge.x, openH / 2, hinge.y);
          leaf.rotation.y = rotY - Math.PI * 0.45;
          leaf.castShadow = true;
          scene.add(leaf);
          track(lg, lm);

          // 门槛地标：俯视时也能定位门
          const tg = new THREE.PlaneGeometry(Math.max(len * 1.5, t * 4), t * 3.4);
          const tm = new THREE.MeshBasicMaterial({
            color: verified ? 0xf59e0b : 0xfbbf24,
            transparent: true,
            opacity: 0.22,
          });
          const th = new THREE.Mesh(tg, tm);
          th.rotation.x = -Math.PI / 2;
          th.rotation.z = -rotY;
          th.position.set(pos.x, 0.1, pos.y);
          scene.add(th);
          track(tg, tm);
        }
      }
    }

    // ---- 连接体：门洞位置的竖向光柱（二维 / 拓扑联动目标）----
    const spaceById = new Map(doc.spaces.map((s) => [s.id, s]));
    for (const c of doc.connectors) {
      const openingId = c.id.startsWith("conn_") ? c.id.slice(5) : null;
      const op = openingId ? doc.openings.find((o) => o.id === openingId) : null;
      const a = spaceById.get(c.from_space_id);
      const z = spaceById.get(c.to_space_id);
      const fb: Point | null =
        a && z
          ? (() => {
              const pa = centroid(a.geometry.points);
              const pz = centroid(z.geometry.points);
              return { x: (pa.x + pz.x) / 2, y: (pa.y + pz.y) / 2 };
            })()
          : null;
      const at = op ? placeOpening(op, doc.walls, fb) : null;
      if (!at) continue;

      // 配色只认「已核验 / 候选 / 不可通行 / 未知」四态，候选连通不得用已核验绿
      const color = CONNECTOR_STATE_COLORS_3D[connectorDisplayState(c)];
      const group = new THREE.Group();
      const bg = new THREE.CylinderGeometry(diag * 0.005, diag * 0.005, wallH * 2, 10);
      const bm = new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.5 });
      const beam = new THREE.Mesh(bg, bm);
      beam.position.y = wallH;
      const rg = new THREE.RingGeometry(diag * 0.01, diag * 0.015, 28);
      const rm = new THREE.MeshBasicMaterial({
        color,
        side: THREE.DoubleSide,
        transparent: true,
        opacity: 0.85,
      });
      const ring = new THREE.Mesh(rg, rm);
      ring.rotation.x = -Math.PI / 2;
      ring.position.y = 0.14;
      group.add(beam, ring);
      group.position.set(at.x, 0, at.y);
      group.userData = { type: "connector", id: c.id };
      scene.add(group);
      connMarkers.set(c.id, group);
      pickables.push(group);
      track(bg, bm, rg, rm);
    }

    // ---- 设施标记 ----
    for (const f of doc.facilities) {
      const color = FACILITY_COLORS[f.kind] ?? 0x94a3b8;
      const r = Math.max(diag * 0.011, 1.1);
      const geo = new THREE.ConeGeometry(r, r * 2.4, 4);
      const mat = new THREE.MeshStandardMaterial({
        color,
        emissive: color,
        emissiveIntensity: 0.6,
        roughness: 0.45,
        metalness: 0.15,
      });
      const m = new THREE.Mesh(geo, mat);
      m.position.set(f.position.x, r * 1.2 + 0.1, f.position.y);
      m.rotation.y = Math.PI / 4;
      m.castShadow = true;
      m.userData = { type: "facility", id: f.id };
      scene.add(m);
      pickables.push(m);
      // 底座圆盘：让设施标记「落地」，俯视时也能一眼定位
      const baseGeo = new THREE.CylinderGeometry(r * 1.7, r * 1.7, r * 0.18, 20);
      const baseMat = new THREE.MeshStandardMaterial({
        color,
        roughness: 0.6,
        metalness: 0.2,
        transparent: true,
        opacity: 0.55,
      });
      const base = new THREE.Mesh(baseGeo, baseMat);
      base.position.set(f.position.x, r * 0.1, f.position.y);
      scene.add(base);
      track(baseGeo, baseMat);
      track(geo, mat);
    }

    // ---- 注记：可读名称 + 类别，深色底板，始终朝向相机 ----
    const labelGroup = new THREE.Group();
    scene.add(labelGroup);
    const spaceLabels = buildSpaceLabels(doc.spaces);
    for (const s of doc.spaces) {
      const pts = s.geometry.points;
      if (pts.length < 3) continue;
      const c = centroid(pts);
      const sp = makeLabel(
        spaceLabels[s.id] ?? s.id,
        kindCn(s.kind),
        spaceColors[s.id] ?? "#94a3b8",
        diag,
        tc
      );
      sp.position.set(c.x, wallH * 1.3, c.y);
      labelGroup.add(sp);
      track(sp.material.map as THREE.Texture, sp.material);
    }

    // ---- 尺寸自适应 ----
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

    // ---- 拾取 + 悬停提示 ----
    const ray = new THREE.Raycaster();
    const ndc = new THREE.Vector2();
    let downAt = { x: 0, y: 0 };
    const pick = (ev: PointerEvent): THREE.Object3D | null => {
      const rect = renderer.domElement.getBoundingClientRect();
      ndc.set(
        ((ev.clientX - rect.left) / rect.width) * 2 - 1,
        -((ev.clientY - rect.top) / rect.height) * 2 + 1
      );
      ray.setFromCamera(ndc, camera);
      const hit = ray.intersectObjects(pickables, true)[0];
      let o: THREE.Object3D | null = hit?.object ?? null;
      while (o && !o.userData.type) o = o.parent;
      return o;
    };
    const onDown = (ev: PointerEvent) => {
      downAt = { x: ev.clientX, y: ev.clientY };
    };
    const onUp = (ev: PointerEvent) => {
      if (Math.hypot(ev.clientX - downAt.x, ev.clientY - downAt.y) > 5) return;
      const o = pick(ev);
      if (!o) {
        onSelect(null);
        return;
      }
      onSelect({ type: o.userData.type, id: o.userData.id });
    };
    const onMove = (ev: PointerEvent) => {
      const d = pick(ev)?.userData as { type?: string; id?: string } | undefined;
      if (statusRef.current) {
        if (!d?.id) {
          statusRef.current.textContent = "拖动旋转 · 滚轮缩放";
        } else if (d.type === "space") {
          statusRef.current.textContent = `悬停：${spaceLabels[d.id] ?? d.id}`;
        } else {
          statusRef.current.textContent = `悬停：${kindCn(d.type)} ${shortId(d.id)}`;
        }
      }
    };
    const el = renderer.domElement;
    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointermove", onMove);

    // ---- 高亮（与二维 / 拓扑联动）----
    const applyHighlight = () => {
      const { spaceId, connectorId } = highlightRef.current;
      for (const [id, mesh] of spaceMeshes) {
        const mat = mesh.material as THREE.MeshStandardMaterial;
        const on = id === spaceId;
        mat.emissive.setHex(on ? 0x2f6bff : 0x000000);
        mat.emissiveIntensity = on ? 0.6 : 0;
        mat.opacity = on ? 1 : 0.95;
        const ol = spaceOutlines.get(id);
        if (ol) {
          const om = ol.material as THREE.LineBasicMaterial;
          if (on) om.color.setHex(0x4f8dff);
          else om.color.set(tc.outline);
          om.opacity = on ? 1 : 0.45;
        }
      }
      for (const [id, g] of connMarkers) {
        const on = id === connectorId;
        g.scale.setScalar(on ? 2 : 1);
        g.traverse((o) => {
          const mm = (o as THREE.Mesh).material as THREE.MeshBasicMaterial | undefined;
          if (mm?.transparent) mm.opacity = on ? 1 : 0.5;
        });
      }
    };
    applyHighlight();

    focusRef.current = (id: string) => {
      const s = spaceById.get(id);
      if (!s) return;
      const c = centroid(s.geometry.points);
      controls.target.set(c.x, wallH * 0.2, c.y);
    };

    let raf = 0;
    const animate = () => {
      raf = requestAnimationFrame(animate);
      controls.update();
      labelGroup.children.forEach((sp) => sp.quaternion.copy(camera.quaternion));
      renderer.render(scene, camera);
    };
    animate();

    const sync = () => applyHighlight();
    mount.addEventListener("mapsense:highlight", sync);

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      mount.removeEventListener("mapsense:highlight", sync);
      el.removeEventListener("pointerdown", onDown);
      el.removeEventListener("pointerup", onUp);
      el.removeEventListener("pointermove", onMove);
      controls.dispose();
      disposables.forEach((d) => d.dispose());
      renderer.dispose();
      if (el.parentElement === mount) mount.removeChild(el);
      focusRef.current = () => {};
    };
  }, [doc, spaceColors, onSelect, theme]);

  // 选中变化：写入 ref 并通知场景应用高亮
  useEffect(() => {
    highlightRef.current = {
      spaceId: selection?.type === "space" ? selection.id : null,
      connectorId: selection?.type === "connector" ? selection.id : null,
    };
    mountRef.current?.dispatchEvent(new Event("mapsense:highlight"));
  }, [selection]);

  if (!doc) {
    return (
      <div className="empty-map">
        <div>未加载地图</div>
      </div>
    );
  }

  return (
    <div className="map3d-wrap">
      <div ref={mountRef} className="map3d-canvas" />
      <div className="map3d-hint muted" ref={statusRef}>
        拖动旋转 · 滚轮缩放
      </div>
      <div className="map3d-legend muted">
        <span>
          <i className="lg3 door" />
          开口（类型待核验）
        </span>
        <span>
          <i className="lg3 win" />
          窗（不可通行）
        </span>
        <span>
          <i className="lg3 conn" />
          候选连接
        </span>
        <span>
          <i className="lg3 fac" />
          设施
        </span>
        <span className="legend-note">墙高为示意，非真实层高</span>
      </div>
      <button
        className="btn tiny ghost abs-reset"
        onClick={() => focusRef.current(selection?.type === "space" ? selection.id : "")}
        disabled={selection?.type !== "space"}
      >
        聚焦选中空间
      </button>
    </div>
  );
}

function makeLabel(
  text: string,
  sub: string,
  accent: string,
  diag: number,
  tc: ThemeColors
): THREE.Sprite {
  const cv = document.createElement("canvas");
  const scale = 3;
  const c0 = cv.getContext("2d")!;
  c0.font = `600 ${15 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
  const w1 = c0.measureText(text).width;
  c0.font = `400 ${11 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
  const w2 = sub ? c0.measureText(sub).width : 0;
  cv.width = Math.ceil(Math.max(w1, w2) + 24 * scale);
  cv.height = Math.ceil((sub ? 42 : 26) * scale);

  const c = cv.getContext("2d")!;
  const r = 6 * scale;
  c.fillStyle = tc.labelBg;
  c.strokeStyle = accent;
  c.lineWidth = 1.8 * scale;
  c.beginPath();
  c.moveTo(r, 0);
  c.lineTo(cv.width - r, 0);
  c.quadraticCurveTo(cv.width, 0, cv.width, r);
  c.lineTo(cv.width, cv.height - r);
  c.quadraticCurveTo(cv.width, cv.height, cv.width - r, cv.height);
  c.lineTo(r, cv.height);
  c.quadraticCurveTo(0, cv.height, 0, cv.height - r);
  c.lineTo(0, r);
  c.quadraticCurveTo(0, 0, r, 0);
  c.closePath();
  c.fill();
  c.stroke();

  c.textAlign = "center";
  c.textBaseline = "middle";
  c.fillStyle = tc.labelText;
  c.font = `600 ${15 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
  c.fillText(text, cv.width / 2, (sub ? 15 : 13) * scale);
  if (sub) {
    c.fillStyle = tc.labelSub;
    c.font = `400 ${11 * scale}px system-ui, "Microsoft YaHei", sans-serif`;
    c.fillText(sub, cv.width / 2, 30 * scale);
  }

  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: false });
  const sp = new THREE.Sprite(mat);
  const worldH = Math.max(diag * 0.042, 4);
  sp.scale.set((worldH * cv.width) / cv.height, worldH, 1);
  sp.renderOrder = 10;
  return sp;
}
