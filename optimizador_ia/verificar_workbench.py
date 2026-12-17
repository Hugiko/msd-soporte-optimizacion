"""Comprueba una pieza en ANSYS WORKBENCH con el mismo modelo que la pieza J del informe (sistema SYS-9).

Crea un proyecto nuevo (no toca el del informe), importa el STEP, monta las condiciones y la malla, lo resuelve y saca
la metrica (von Mises maximo fuera de las zonas excluidas, tabla 5 del informe):
  - Remote Force deformable de 42 258 N en los dos orificios del bulon, en el punto medio entre orejetas;
  - Remote Displacement deformable uz = 0 en el asiento de cada perno (mismas caras y pilotos que la J);
  - Cylindrical Support (radial y tangencial fijos, axial libre) en los 4 taladros;
  - Compression Only Support en la cara de apoyo y las dos franjas delanteras de 1 mm;
  - malla de los pasos del aligerado (sistema G): Tet10 de 4 mm con dos esferas de influencia de 20 mm de radio y
    3 mm de elemento en los ejes de los orificios del bulon (la J da ahi 197,9 MPa).

Uso:  python verificar_workbench.py <pieza.step> <carpeta_salida> [nombre]
Requiere que no haya otra sesion de Ansys abierta (licencia Student); si el optimizador esta calculando, espera.
El optimizador, a su vez, espera mientras Workbench esta abierto.
"""
import re, os, sys, json, time, shutil, subprocess
import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import evaluador as ev          # noqa: E402
import run_mapdl                # noqa: E402

RUNWB2 = r"C:\Program Files\ANSYS Inc\ANSYS Student\v261\Framework\bin\Win64\RunWB2.exe"
H_GLOBAL, ESFERA_H = float(os.environ.get("WB_H", "4.0")), 3.0
ESFERA_R = float(os.environ.get("WB_ESFERA_R", "20"))

MECH = r'''
import math, traceback
LOGF = r"__LOG__"
def L(msg):
    import codecs
    try:
        t = unicode(msg)
    except Exception:
        t = repr(msg)
    f = codecs.open(LOGF, "a", "utf-8"); f.write(t + u"\n"); f.close()
try:
    ExtAPI.Application.ActiveUnitSystem = MechanicalUnitSystem.StandardNMM
    D = __DATOS__
    body_geo = DataModel.GeoData.Assemblies[0].Parts[0].Bodies[0]
    L("caras del solido: %d" % body_geo.Faces.Count)
    ESC = [1.0]
    def verts(face):
        pts = []
        for e in face.Edges:
            for v in e.Vertices:
                pts.append((v.X * ESC[0], v.Y * ESC[0], v.Z * ESC[0]))
        return pts
    # la API de geometria puede dar metros o milimetros: la pieza mide ~180 mm
    mx = 0.0
    for f in body_geo.Faces:
        for p in verts(f):
            mx = max(mx, abs(p[0]), abs(p[1]), abs(p[2]))
    ESC[0] = 1000.0 if mx < 1.0 else 1.0
    L("coordenada maxima %.4f -> escala %g" % (mx, ESC[0]))
    def tipo(face):
        return str(face.SurfaceType)
    def normal_plana(pts):
        a = pts[0]
        for i in range(1, len(pts)):
            for j in range(i + 1, len(pts)):
                u = [pts[i][k] - a[k] for k in range(3)]; v = [pts[j][k] - a[k] for k in range(3)]
                n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
                m = math.sqrt(sum(x * x for x in n))
                if m > 1e-6 * (1 + sum(x * x for x in u)):
                    return [x / m for x in n]
        return None
    tipos = {}
    for f in body_geo.Faces:
        t = tipo(f); tipos[t] = tipos.get(t, 0) + 1
        if tipos[t] <= 3:
            vs = verts(f)
            L("muestra %s: %d vertices, %s; centroide %s" % (t, len(vs), [tuple(round(x, 2) for x in p) for p in vs[:3]], [round(x * ESC[0], 2) for x in f.Centroid]))
    L("tipos de cara: %s" % tipos)
    sel = {"PERNOS": [], "BULON": [], "BASE": [], "ARANDELA1": [], "ARANDELA2": [], "ARANDELA3": [], "ARANDELA4": []}
    for f in body_geo.Faces:
        vs = verts(f)
        t = tipo(f)
        if not vs:
            # cara limitada solo por circunferencias completas (sin vertices): arandela por centroide y area
            c = [x * ESC[0] for x in f.Centroid]
            for i, (px, py, pz, r0, r1) in enumerate(D["asientos"]):
                if "Plan" in t and abs(c[2] - pz) < 0.05 and math.hypot(c[0] - px, c[1] - py) < 2.0 and f.Area * ESC[0] ** 2 < 1.1 * math.pi * r1 ** 2:
                    sel["ARANDELA%d" % (i + 1)].append(f.Id)
                    L("ARANDELA%d: cara %d sin vertices, area %.1f mm2" % (i + 1, f.Id, f.Area * ESC[0] ** 2))
            continue
        if "Cyl" in t:
            for (x, y, r) in D["pernos"]:
                if all(abs(math.hypot(p[0] - x, p[1] - y) - r) < 0.08 for p in vs):
                    sel["PERNOS"].append(f.Id)
            c, a, R = D["bulon_c"], D["bulon_eje"], D["bulon_r"]
            ok = True
            for p in vs:
                w = [p[k] - c[k] for k in range(3)]
                tt = sum(w[k] * a[k] for k in range(3))
                rad = math.sqrt(max(0.0, sum(x * x for x in w) - tt * tt))
                if abs(rad - R) > 0.08:
                    ok = False; break
            if ok:
                sel["BULON"].append(f.Id)
            continue
        if "Plan" not in t:
            for i, (px, py, pz, r0, r1) in enumerate(D["asientos"]):
                if all(abs(p[2] - pz) < 0.05 and r0 - 0.1 <= math.hypot(p[0] - px, p[1] - py) <= r1 + 0.1 for p in vs):
                    sel["ARANDELA%d" % (i + 1)].append(f.Id)
                    L("ARANDELA%d: cara %d de tipo %s" % (i + 1, f.Id, t))
            continue
        n = normal_plana(vs)
        if n is None:
            continue
        if all(abs(p[2]) < 1e-3 for p in vs):
            sel["BASE"].append(f.Id); continue
        for fr in D["franjas"]:
            nf, p0, y0, y1 = fr[0:3], fr[3:6], fr[6], fr[7]
            if abs(sum(n[k] * nf[k] for k in range(3))) > 0.99 and all(
                    p[2] <= 1.05 and y0 - 0.1 <= p[1] <= y1 + 0.1 and abs(sum((p[k] - p0[k]) * nf[k] for k in range(3))) < 0.05
                    for p in vs):
                sel["BASE"].append(f.Id)
        if abs(n[2]) > 0.999:
            for i, (px, py, pz, r0, r1) in enumerate(D["asientos"]):
                if all(abs(p[2] - pz) < 0.05 and r0 - 0.1 <= math.hypot(p[0] - px, p[1] - py) <= r1 + 0.1 for p in vs):
                    sel["ARANDELA%d" % (i + 1)].append(f.Id)
    for k in sorted(sel):
        L("seleccion %s: %d caras" % (k, len(sel[k])))
    for i, (px, py, pz, r0, r1) in enumerate(D["asientos"]):
        if sel["ARANDELA%d" % (i + 1)]:
            continue
        L("diag ARANDELA%d: asiento z %.3f r %.2f..%.2f" % (i + 1, pz, r0, r1))
        for f in body_geo.Faces:
            vs = verts(f)
            if vs and min(math.hypot(p[0] - px, p[1] - py) for p in vs) < 25 and abs(vs[0][2] - pz) < 3:
                rr = [math.hypot(p[0] - px, p[1] - py) for p in vs]
                L("diag   cara %d (%s): z %.3f..%.3f r %.2f..%.2f (%d vertices)" % (f.Id, tipo(f), min(p[2] for p in vs), max(p[2] for p in vs), min(rr), max(rr), len(vs)))
    def named(name, ids):
        s = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
        s.Ids = ids
        ns = Model.AddNamedSelection(); ns.Location = s; ns.Name = name
        return ns
    ns = dict((k, named(k, v)) for k, v in sel.items() if v)
    body = Model.Geometry.GetChildren(DataModelObjectCategory.Body, True)[0]
    body.Material = "Acero S235"
    mesh = Model.Mesh
    mesh.ElementOrder = ElementOrder.Quadratic
    mesh.ElementSize = Quantity(D["h"], "mm")
    if D.get("adaptativo") is not None:
        mesh.UseAdaptiveSizing = bool(D["adaptativo"])
        mesh.CaptureCurvature = False
        mesh.CaptureProximity = False
    if D.get("defeature"):
        mesh.DefeatureTolerance = Quantity(D["defeature"], "mm")
    if D.get("crecimiento"):
        mesh.GrowthRate = D["crecimiento"]
    for nombre in ("UseAdaptiveSizing", "Resolution", "GrowthRate", "GrowthRateType", "SpanAngleCenter", "TransitionOption"):
        try:
            L("malla ajuste %s = %s" % (nombre, getattr(mesh, nombre)))
        except Exception as e:
            pass
    bsel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities); bsel.Ids = [body_geo.Id]
    for i, c in enumerate(D["esferas"]):
        cs = Model.CoordinateSystems.AddCoordinateSystem()
        cs.OriginX = Quantity(c[0], "mm"); cs.OriginY = Quantity(c[1], "mm"); cs.OriginZ = Quantity(c[2], "mm")
        cs.Name = "Esfera bulon %d" % (i + 1)
        sz = mesh.AddSizing()
        sz.Type = SizingType.SphereOfInfluence
        sz.Location = bsel
        sz.SphereCenter = cs
        sz.SphereRadius = Quantity(D["esfera_r"], "mm")
        sz.ElementSize = Quantity(D["esfera_h"], "mm")
    an = Model.Analyses[0]
    rf = an.AddRemoteForce()
    rf.Location = ns["BULON"]
    rf.XCoordinate = Quantity(D["piloto"][0], "mm"); rf.YCoordinate = Quantity(D["piloto"][1], "mm"); rf.ZCoordinate = Quantity(D["piloto"][2], "mm")
    rf.DefineBy = LoadDefineBy.Components
    rf.XComponent.Output.DiscreteValues = [Quantity(D["fuerza"][0], "N")]
    rf.YComponent.Output.DiscreteValues = [Quantity(D["fuerza"][1], "N")]
    rf.ZComponent.Output.DiscreteValues = [Quantity(D["fuerza"][2], "N")]
    rf.Behavior = LoadBehavior.Deformable
    rf.Name = "Carga 42258 N"
    for i in range(4):
        k = "ARANDELA%d" % (i + 1)
        if k not in ns:
            L("AVISO: sin caras para %s" % k); continue
        rd = an.AddRemoteDisplacement()
        rd.Location = ns[k]
        p = D["pilotos"][i]
        rd.XCoordinate = Quantity(p[0], "mm"); rd.YCoordinate = Quantity(p[1], "mm"); rd.ZCoordinate = Quantity(p[2], "mm")
        rd.ZComponent.Output.DiscreteValues = [Quantity(0.0, "mm")]
        rd.Behavior = LoadBehavior.Deformable
        rd.Name = "Perno %d uz=0" % (i + 1)
    cy = an.AddCylindricalSupport()
    cy.Location = ns["PERNOS"]
    for nombre, val in (("RadialDOF", "Fixed"), ("AxialDOF", "Free"), ("TangentialDOF", "Fixed"),
                        ("Radial", "Fixed"), ("Axial", "Free"), ("Tangential", "Fixed")):
        try:
            setattr(cy, nombre, getattr(FixedOrFree, val))
        except:
            pass
    co = an.AddCompressionOnlySupport()
    co.Location = ns["BASE"]
    sol = an.Solution
    sol.AddEquivalentStress()
    sol.AddTotalDeformation()
    L("condiciones creadas; mallando")
    mesh.GenerateMesh()
    L("malla: %s nodos, %s elementos" % (mesh.Nodes, mesh.Elements))
    fallo_malla = (not mesh.Nodes) or any(("cannot generate a mesh" in m.DisplayString) or ("failed to mesh" in m.DisplayString)
                                          for m in ExtAPI.Application.Messages)
    if fallo_malla and D.get("patch_independent"):
        # caras facetadas (herramientas de malla): el mallador patch-conforming no puede con las aristas diminutas;
        # el patch independent (octree) esta hecho para geometria sucia y respeta las selecciones con nombre
        for m in ExtAPI.Application.Messages:
            L("mensaje (patch conforming): %s" % m.DisplayString)
        met = mesh.AddAutomaticMethod()
        met.Location = bsel
        for nombre in ("AllTriAllTet", "Tetrahedrons", "AllTet"):
            try:
                met.Method = getattr(MethodType, nombre); break
            except:
                pass
        try:
            met.Algorithm = MeshMethodAlgorithm.PatchIndependent
        except Exception as e:
            L("AVISO: no se pudo poner patch independent: %s" % e)
        L("metodo: propiedades %s" % [p for p in dir(met) if ("Size" in p or "Defin" in p or "Feature" in p or "Curv" in p)])
        for nombre, val in (("DefinedBy", "PatchIndependentDefineType.MaxElementSize"), ("MaximumElementSize", None),
                            ("ElementSize", None)):
            try:
                if val:
                    setattr(met, nombre, eval(val))
                else:
                    setattr(met, nombre, Quantity(D["h"], "mm"))
                L("metodo: %s puesto" % nombre)
            except Exception as e:
                L("metodo: %s no (%s)" % (nombre, e))
        for nombre, val in (("MinimumSizeLimit", Quantity(0.5, "mm")), ("CurvatureNormalAngle", Quantity(30.0, "deg")),
                            ("FeatureAngle", Quantity(20.0, "deg"))):
            try:
                setattr(met, nombre, val); L("metodo: %s puesto" % nombre)
            except Exception as e:
                L("metodo: %s no (%s)" % (nombre, e))
        b2 = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities); b2.Ids = [body_geo.Id]
        try:
            met.Location = body
        except Exception as e:
            L("metodo: Location=body no (%s); con seleccion con nombre" % e)
            met.Location = named("CUERPO", [body_geo.Id])
        L("metodo de malla: %s / %s" % (met.Method, met.Algorithm))
        mesh.ClearGeneratedData()
        mesh.GenerateMesh()
        L("malla (patch independent): %s nodos, %s elementos" % (mesh.Nodes, mesh.Elements))
        for c in list(mesh.Children) + list(Model.CoordinateSystems.Children):
            try:
                L("metodo: estado %s = %s" % (c.Name, c.ObjectState))
            except:
                pass
        for p in dir(met):
            if p[0].isupper():
                try:
                    v = getattr(met, p)
                    if not callable(v):
                        L("metodo prop %s = %s" % (p, v))
                except:
                    pass
        try:
            L("metodo: ubicacion %s, DefinedBy=%s Max=%s" % (list(met.Location.Ids), met.DefinedBy, met.MaximumElementSize))
        except Exception as e:
            L("metodo: no se pudo leer (%s)" % e)
    for c in mesh.Children:
        try:
            L("control de malla %s: tipo %s, radio %s, tamano %s, suprimido %s, centro %s (%s, %s, %s), comportamiento %s" % (c.Name, c.Type, c.SphereRadius, c.ElementSize, c.Suppressed, c.SphereCenter.Name, c.SphereCenter.OriginX, c.SphereCenter.OriginY, c.SphereCenter.OriginZ, c.Behavior))
        except:
            L("control de malla %s" % c.Name)
    for m in ExtAPI.Application.Messages:
        L("mensaje: %s" % m.DisplayString)
        try:
            ids = list(m.Location.Ids)
        except:
            ids = []
        for i in ids[:40]:
            try:
                g = DataModel.GeoData.GeoEntityById(i)
                c = [round(x * ESC[0], 2) for x in g.Centroid]
                try:
                    tam = "area %.4f mm2" % (g.Area * ESC[0] ** 2)
                except:
                    tam = "long %.4f mm" % (g.Length * ESC[0])
                L("problema: %s %d %s en %s" % (g.GetType().Name, i, tam, c))
                try:
                    pv = []
                    for e in g.Edges:
                        for v in e.Vertices:
                            pv.append([round(v.X * ESC[0], 3), round(v.Y * ESC[0], 3), round(v.Z * ESC[0], 3)])
                    if not pv:
                        pv = [[round(v.X * ESC[0], 3), round(v.Y * ESC[0], 3), round(v.Z * ESC[0], 3)] for v in g.Vertices]
                    L("   vertices %s" % pv[:60])
                except Exception as e:
                    pass
                try:
                    L("   tipo %s, aristas %s" % (g.SurfaceType, [(str(e.CurveType), round(e.Length * ESC[0], 3), [tuple(round(x, 2) for x in (v.X * ESC[0], v.Y * ESC[0], v.Z * ESC[0])) for v in e.Vertices]) for e in g.Edges]))
                except Exception as e:
                    L("   sin detalle (%s)" % e)
            except Exception as e:
                L("problema: id %d (%s)" % (i, e))
    L("MONTAJE OK")
except Exception:
    L("ERROR: " + traceback.format_exc())
'''

SOLVE = r'''
LOGF = r"__LOG__"
def L(msg):
    import codecs
    try:
        t = unicode(msg)
    except Exception:
        t = repr(msg)
    f = codecs.open(LOGF, "a", "utf-8"); f.write(t + u"\n"); f.close()
try:
    an = Model.Analyses[0]
    try:                                   # la licencia Student admite hasta 4 nucleos
        cfg = ExtAPI.Application.SolveConfigurations["My Computer"]
        cfg.SolveProcessSettings.MaxNumberOfCores = 4
        L("nucleos del calculo: %s" % cfg.SolveProcessSettings.MaxNumberOfCores)
    except Exception as e:
        L("AVISO nucleos: %s" % e)
    an.Solve(True)
    L("resuelto. estado: %s" % an.Solution.ObjectState)
    for m in ExtAPI.Application.Messages:
        L("mensaje: %s" % m.DisplayString)
    for r in an.Solution.Children:
        try:
            L("%s: max %s" % (r.Name, r.Maximum))
        except:
            pass
    L("DIR " + an.WorkingDir)
    L("FIN OK")
except Exception as e:
    import traceback
    L("ERROR al resolver: " + traceback.format_exc())
'''

JOURNAL = r'''# encoding: utf-8
SetScriptVersion(Version="26.1")
template1 = GetTemplate(TemplateName="Static Structural", Solver="ANSYS")
system1 = template1.CreateSystem()
ed = system1.GetContainer(ComponentName="Engineering Data")
mat = ed.CreateMaterial(Name="Acero S235")
p1 = mat.CreateProperty(Name="Density")
p1.SetData(Variables=["Density"], Values=[["7850 [kg m^-3]"]])
p2 = mat.CreateProperty(Name="Elasticity", Behavior="Isotropic")
p2.SetData(Variables=["Young's Modulus"], Values=[["2.1E+11 [Pa]"]])
p2.SetData(Variables=["Poisson's Ratio"], Values=[["0.3"]])
p3 = mat.CreateProperty(Name="Tensile Yield Strength")
p3.SetData(Variables=["Tensile Yield Strength"], Values=[["2.35E+08 [Pa]"]])
import traceback
def JL(m):
    import codecs
    try:
        t = unicode(m)
    except Exception:
        t = repr(m)
    f = codecs.open(r"__JLOG__", "a", "utf-8"); f.write(t + u"\n"); f.close()
try:
    geo = system1.GetContainer(ComponentName="Geometry")
    geo.SetFile(FilePath=r"__STEP__")
    JL("geometria asignada")
    try:
        system1.GetComponent(Name="Geometry").Update(AllDependencies=True)
        JL("geometria actualizada")
    except:
        JL("AVISO geometria Update: " + traceback.format_exc())
    system1.GetComponent(Name="Model").Refresh()
    JL("modelo refrescado")
    model1 = system1.GetContainer(ComponentName="Model")
    model1.Edit(Interactive=False)
    JL("mechanical abierto")
    model1.SendCommand(Language="Python", Command=open(r"__MECH__").read())
    model1.SendCommand(Language="Python", Command=open(r"__SOLVE__").read())
    model1.Exit()
    JL("mechanical cerrado")
except:
    JL("ERROR " + traceback.format_exc())
Save(FilePath=r"__WBPJ__", Overwrite=True)
'''

POST = r'''/BATCH
/POST1
FILE,'file','rst'
SET,LAST
ESEL,S,ENAME,,187
NSLE,S
*GET,NMAX,NODE,0,NUM,MAX
*DIM,R,ARRAY,NMAX,5
*VGET,R(1,1),NODE,1,LOC,X
*VGET,R(1,2),NODE,1,LOC,Y
*VGET,R(1,3),NODE,1,LOC,Z
*VGET,R(1,4),NODE,1,S,EQV
*VGET,R(1,5),NODE,1,NSEL
*CFOPEN,nodal,txt
*VWRITE,R(1,1),R(1,2),R(1,3),R(1,4),R(1,5)
(5E17.8)
*CFCLOS
*GET,NNOD,NODE,0,COUNT
*CFOPEN,cuenta,txt
*VWRITE,NNOD
(F12.0)
*CFCLOS
FINISH
'''


def log(msg, logfile=None):
    linea = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(linea, flush=True)
    if logfile:
        with open(logfile, "a", encoding="utf-8") as f:
            f.write(linea + "\n")


def _ocupado():
    out = subprocess.run(["tasklist"], capture_output=True, text=True).stdout.lower()
    return [p for p in ("ansys.exe", "ansyswbu.exe", "ansysfww.exe", "mapdl.exe") if p in out]


def _datos():
    cj = ev.condiciones_J()
    asientos = []
    for i in range(4):
        tri = np.asarray(cj[f"arandela{i + 1}"], float).reshape(-1, 2)
        p = np.asarray(cj[f"piloto{i + 1}"], float)
        r = np.hypot(tri[:, 0] - p[0], tri[:, 1] - p[1])
        asientos.append([float(p[0]), float(p[1]), float(p[2]), float(r.min()), float(r.max())])
    return dict(
        pernos=[[float(x), float(y), float(r)] for x, y, r in ev.PERNOS],
        bulon_c=[float(v) for v in (ev.BULON_C[0] + ev.BULON_C[1]) / 2], bulon_eje=[float(v) for v in ev.BULON_EJE],
        bulon_r=float(ev.BULON_R), franjas=[[float(v) for v in fr] for fr in np.asarray(cj["franjas"], float)],
        asientos=asientos, pilotos=[[a[0], a[1], a[2]] for a in asientos],
        piloto=[float(v) for v in ev.PILOTO], fuerza=[float(v) for v in ev.FUERZA],
        h=H_GLOBAL, esferas=[] if not os.environ.get("WB_ESFERAS") else [[float(v) for v in c] for c in ev.BULON_C], esfera_r=ESFERA_R, esfera_h=ESFERA_H,
        crecimiento=float(os.environ.get("WB_CRECIMIENTO", "0")) or None,
        defeature=float(os.environ.get("WB_DEFEATURE", "0")) or None,
        patch_independent=bool(os.environ.get("WB_PI")),
        adaptativo=(None if os.environ.get("WB_ADAPTATIVO") is None else int(os.environ["WB_ADAPTATIVO"])))


def verificar(step, out, nombre="pieza", logfile=None, timeout=5400):
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    logfile = logfile or os.path.join(out, "verificacion.log")
    stepc = os.path.join(out, nombre + os.path.splitext(step)[1])
    if os.path.abspath(step) != stepc:
        shutil.copy(step, stepc)
    mlog = os.path.join(out, "_mechanical.log")
    if os.path.exists(mlog):
        os.remove(mlog)
    mp, sp = os.path.join(out, "_montaje.py"), os.path.join(out, "_resolver.py")
    open(mp, "w").write(MECH.replace("__LOG__", mlog).replace("__DATOS__", repr(_datos())))
    open(sp, "w").write(SOLVE.replace("__LOG__", mlog))
    wbpj = os.path.join(out, nombre + ".wbpj")
    jp = os.path.join(out, "_crear.wbjn")
    open(jp, "w").write(JOURNAL.replace("__STEP__", stepc).replace("__MECH__", mp).replace("__SOLVE__", sp)
                        .replace("__WBPJ__", wbpj).replace("__JLOG__", os.path.join(out, "_journal.log")))
    while _ocupado():
        log(f"Ansys ocupado ({', '.join(_ocupado())}): se espera", logfile)
        time.sleep(30)
    log(f"Workbench (sin ventana): proyecto {nombre}.wbpj, montaje y calculo ...", logfile)
    t0 = time.time()
    p = subprocess.Popen([RUNWB2, "-B", "-R", jp], cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, errors="ignore")
    try:
        txt, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        txt = "TIMEOUT"
    open(os.path.join(out, "_workbench.log"), "w", errors="ignore").write(txt or "")
    m = open(mlog, errors="ignore").read() if os.path.exists(mlog) else ""
    for linea in m.splitlines():
        if linea.startswith(("seleccion", "malla", "resuelto", "Equivalent", "Total", "AVISO", "ERROR", "caras", "metodo", "diag")):
            log("  WB: " + linea[:300], logfile)
    log(f"Workbench termino en {time.time() - t0:.0f} s", logfile)
    if "FIN OK" not in m or "estado: Solved" not in m:
        problemas = leer_problemas(m)
        log(f"Workbench NO resuelve: {len(problemas)} entidad(es) que no se mallan", logfile)
        for q in problemas:
            log(f"  problema: {q['tipo']} {q['tam']} en {q['xyz']}", logfile)
        return dict(ok=False, problemas=problemas, wbpj=wbpj)
    res = postproceso(out, nombre, stepc, wbpj, m, logfile)
    res["ok"] = True
    return res


FALLOS_MALLA = ("failed to mesh", "cannot be meshed", "not be oriented", "cannot generate")


def leer_problemas(m):
    """Entidades que Mechanical senala en los mensajes de fallo de mallado (no los avisos)."""
    out, vistos, fallo = [], set(), False
    for l in m.splitlines():
        if l.startswith("mensaje"):
            fallo = any(k in l for k in FALLOS_MALLA)
        elif l.startswith("problema:") and fallo:
            g = re.search(r"problema: (\w+) (\d+) (.*?) en \[(.*?)\]", l)
            if not g:
                continue
            xyz = [round(float(v), 2) for v in g.group(4).split(",")]
            if tuple(xyz) in vistos:
                continue
            vistos.add(tuple(xyz))
            out.append(dict(tipo=g.group(1), id=int(g.group(2)), tam=g.group(3), xyz=xyz, vertices=[]))
        elif l.startswith("   vertices ") and fallo and out:
            try:
                out[-1]["vertices"] = json.loads(l[len("   vertices "):])
            except Exception:
                pass
    return out


def postproceso(out, nombre, stepc, wbpj, m, logfile=None):
    wd = [l[4:].strip() for l in m.splitlines() if l.startswith("DIR ")][-1]
    rst = os.path.join(wd, "file.rst")
    if not os.path.exists(rst):                    # al guardar, Workbench mueve el temporal a <proyecto>_files
        import glob
        cand = sorted(glob.glob(os.path.join(out, nombre + "_files", "**", "file.rst"), recursive=True), key=os.path.getmtime)
        if not cand:
            raise RuntimeError("no se encuentra file.rst del calculo de Workbench")
        rst = cand[-1]
    post = os.path.join(out, "post")
    os.makedirs(post, exist_ok=True)
    shutil.copy(rst, os.path.join(post, "file.rst"))
    open(os.path.join(post, "post.inp"), "w").write(POST)
    r = run_mapdl.run(post, "post.inp", timeout=900, job="post", logfile=logfile)
    R = np.loadtxt(os.path.join(post, "nodal.txt"))
    R = R[R[:, 4] > 0.5]
    xyz, vm = R[:, :3], R[:, 3]
    ex = ev.mascara_excluida(xyz)
    k = int(np.argmax(np.where(ex, -1, vm)))
    res = dict(step=stepc, wbpj=wbpj, nodos=int(len(R)), metrica_MPa=float(vm[k]), max_xyz=np.round(xyz[k], 2).tolist(),
               vm_max_sin_excluir_MPa=float(vm.max()))
    json.dump(res, open(os.path.join(out, "resultado_workbench.json"), "w"), indent=1)
    log(f"METRICA WORKBENCH: {res['metrica_MPa']:.1f} MPa en {res['max_xyz']} ({res['nodos']} nodos)", logfile)
    return res


if __name__ == "__main__":
    if "--solo-post" in sys.argv:                  # el calculo ya esta hecho: solo la metrica
        o, n = os.path.abspath(sys.argv[2]), sys.argv[3]
        postproceso(o, n, sys.argv[1], os.path.join(o, n + ".wbpj"),
                    open(os.path.join(o, "_mechanical.log"), errors="ignore").read(), os.path.join(o, "verificacion.log"))
    else:
        verificar(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "pieza")

