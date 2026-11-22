# -*- coding: utf-8 -*-
"""
Comprobación independiente de una lectura de la IA contra el texto que lleva dentro el propio PDF.

Una factura digital (PDF generado por un programa) suele llevar el texto incrustado. Si el total, el número de factura y el NIF del emisor
que ha leído la IA aparecen en ese texto, la lectura queda "confirmada" sin que nadie la mire. Si el PDF es un escaneo o una foto
(sin texto) no se puede comprobar y la factura sigue el camino de siempre.

Esta comprobación SOLO ANOTA un estado; no manda nada a Revisión ni cambia datos. Estados:
  confirmada  total, nº de factura y NIF del emisor (si los hay) aparecen en el texto
  parcial     hay texto, pero alguno de esos datos no se ha podido encontrar (conviene comprobarla)
  sin_texto   no es un PDF con texto (foto, escaneo, imagen): no se puede comprobar
"""

import io
import re

_MIN_TEXTO = 40
_PAGINAS = 6
_IMPORTE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.\s]\d{3})+|\d+)[.,](\d{2})(?![\d])")


def _texto_pdf(contenido):
    if not contenido or not contenido[:5] == b"%PDF-":
        return None
    try:
        from pypdf import PdfReader
        lector = PdfReader(io.BytesIO(contenido))
        return "\n".join((pg.extract_text() or "") for pg in lector.pages[:_PAGINAS])
    except Exception:
        return None


def _importes(texto):
    """Conjunto de importes (en céntimos) que aparecen en el texto, con coma o punto decimal."""
    vistos = set()
    for m in _IMPORTE.finditer(texto):
        entero = re.sub(r"[.\s]", "", m.group(1))
        vistos.add(int(entero) * 100 + int(m.group(2)))
    return vistos


def _alfanum(s):
    return re.sub(r"[^0-9A-Za-z]", "", s or "").upper()


def _a_centimos(x):
    try:
        return int(round(abs(float(x)) * 100))
    except (TypeError, ValueError):
        return None


def verificar(contenido, factura):
    """-> {"estado": ..., "total": bool|None, "numero": bool|None, "nif_emisor": bool|None}. Nunca lanza."""
    try:
        texto = _texto_pdf(contenido)
        if texto is None or len(texto.strip()) < _MIN_TEXTO:
            return {"estado": "sin_texto"}
        plano = _alfanum(texto)
        comprobado = {}

        total = _a_centimos(factura.get("total_factura"))
        importes = _importes(texto)
        # el total debe aparecer Y ser el mayor importe del documento (así no se da por buena una base o un IVA leídos como total)
        comprobado["total"] = bool(total) and total in importes and total >= max(importes)

        numero = _alfanum(factura.get("num_factura"))
        comprobado["numero"] = (numero in plano) if len(numero) >= 3 else None      # un número muy corto casaría con cualquier cosa

        cif = _alfanum((factura.get("emisor") or {}).get("cif_nif"))
        comprobado["nif_emisor"] = (cif in plano) if cif else None

        valores = [v for v in comprobado.values() if v is not None]
        ok = bool(valores) and all(valores) and comprobado["total"] is True
        return {"estado": "confirmada" if ok else "parcial", **comprobado}
    except Exception:
        return {"estado": "sin_texto"}
