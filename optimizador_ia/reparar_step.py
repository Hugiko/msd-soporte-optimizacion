"""Repara un STEP exportado de SpaceClaim para que gmsh lo malle: divide las caras cerradas (periodicas) y arregla la
topologia con OpenCascade. Comprueba que el volumen no cambia. Uso: python reparar_step.py entrada.step salida.step"""
import sys
import cadquery as cq
from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed, ShapeUpgrade_UnifySameDomain
from OCP.ShapeFix import ShapeFix_Shape


def reparar(entrada, salida):
    s = cq.importers.importStep(entrada).val()
    v0 = s.Volume()
    fx = ShapeFix_Shape(s.wrapped); fx.Perform()
    dc = ShapeUpgrade_ShapeDivideClosed(fx.Shape()); dc.SetNbSplitPoints(1); dc.Perform()
    r = cq.Shape.cast(dc.Result())
    sols = r.Solids() if hasattr(r, "Solids") else [r]
    r = max(sols, key=lambda q: q.Volume())
    v1 = r.Volume()
    cq.exporters.export(cq.Workplane().add(r), salida)
    print(f"volumen {v0:.1f} -> {v1:.1f} mm3 ({(v1 - v0) / v0 * 100:+.3f} %), valido: {r.isValid()}, caras {len(r.Faces())}")
    return v1


if __name__ == "__main__":
    reparar(sys.argv[1], sys.argv[2])
