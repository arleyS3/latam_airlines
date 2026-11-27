#!/usr/bin/env python3
"""Referencia independiente del umbral F2 para el contraste diferencial de T16.

``umbral_f2_referencia`` no usa ``precision_recall_curve``: recorre cada umbral
candidato (cada puntaje distinto), cuenta verdaderos/falsos positivos y falsos
negativos directamente y calcula ``F2 = 5PR / (4P + R)``. Con eso se comprueba
que la implementación del módulo elige el mismo umbral y aplica la misma regla
de desempate del cuaderno (F2 máxima y, en empate, el umbral **más alto**).
"""

from __future__ import annotations

import math

TOLERANCIA = 1e-12


def f2_de(predicciones: list[bool], etiquetas: list[int]) -> float:
    verdaderos = sum(1 for pred, real in zip(predicciones, etiquetas) if pred and real)
    falsos_positivos = sum(
        1 for pred, real in zip(predicciones, etiquetas) if pred and not real
    )
    falsos_negativos = sum(
        1 for pred, real in zip(predicciones, etiquetas) if not pred and real
    )
    denominador_precision = verdaderos + falsos_positivos
    denominador_recall = verdaderos + falsos_negativos
    if denominador_precision == 0 or denominador_recall == 0:
        return 0.0
    precision = verdaderos / denominador_precision
    recall = verdaderos / denominador_recall
    denominador = 4 * precision + recall
    if denominador == 0:
        return 0.0
    return 5 * precision * recall / denominador


def umbral_f2_referencia(etiquetas: list[int], puntajes: list[float]) -> float:
    candidatos = sorted(set(float(p) for p in puntajes))
    mejor_f2 = -1.0
    mejor_umbral = math.nan
    for umbral in candidatos:
        predicciones = [puntaje >= umbral for puntaje in puntajes]
        f2 = f2_de(predicciones, etiquetas)
        if f2 > mejor_f2 + TOLERANCIA:
            mejor_f2 = f2
            mejor_umbral = umbral
        elif math.isclose(f2, mejor_f2, rel_tol=0, abs_tol=TOLERANCIA):
            # Regla del cuaderno: en empate se emite menos alertas.
            if umbral > mejor_umbral:
                mejor_umbral = umbral
    return mejor_umbral


def f2_maxima_referencia(etiquetas: list[int], puntajes: list[float]) -> float:
    candidatos = sorted(set(float(p) for p in puntajes))
    return max(
        f2_de([puntaje >= umbral for puntaje in puntajes], etiquetas)
        for umbral in candidatos
    )
