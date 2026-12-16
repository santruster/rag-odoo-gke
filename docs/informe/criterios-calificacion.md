# Criterios de calificación (fijados antes de la evaluación oficial)

Rúbrica base: 2 = correcta y completa (todos los datos clave); 1 = al menos un dato clave concreto y correcto,
pero parcial; 0 = incorrecta, inventada, genérica o abstención en una pregunta válida.

Reglas para que las decisiones sean consistentes:

1. **Un dato clave cuenta si está en sustancia, aunque esté dicho con otras palabras.**
   "Ventas → Configuración → marcar Factura proforma" cubre "Ajustes" si el camino lleva al lugar correcto.
2. **Un dato faltante cubierto por una cita correcta cuenta como presente.**
3. **Una instrucción que lleva a un lugar que no existe impide el 2** (máximo 1), aunque estén todos los datos clave.
   Ejemplo (q01): "en la opción Facturas proforma verá el botón": ese menú no existe; el botón está en el presupuesto.
4. **Mencionar "el contexto" o "la fuente [n]" no se penaliza en la rúbrica**: es estilo y se mide aparte (objetivo de rag-v2).
5. **Pasos de más que son correctos no penalizan.** Pasos de más que son incorrectos aplican la regla 3.
6. **Abstención en una válida = 0**, aunque sea "prudente".

## Regla de reemplazo (versión final, fijada el 14/12, antes de la evaluación oficial)

La versión nueva reemplaza al campeón vigente solo si se cumplen los 5 criterios:
1. la media de la rúbrica sobre las válidas sube **≥ 0,2** (con 15 válidas = 3 puntos);
2. la suba es **mayor que 2 × la variación** entre corridas (la mayor de las dos versiones);
3. **mejoran más preguntas de las que empeoran** (comparación pareada, media por pregunta);
4. **no bajan los rechazos correctos** (fuera de alcance + cercanas);
5. **latencia:** p95 (válidas + cercanas) **≤ 120 s**, el umbral operativo de la alerta, y, **si las dos versiones
   tienen la misma arquitectura** (RAG contra RAG), el p95 no sube más de 20 %.

**Corrección del criterio 5 (antes de evaluar):** la versión original ("el p95 no sube más de 20 %") hacía imposible
que cualquier RAG reemplazara al baseline: agregar recuperación y ~1100 tokens de contexto multiplica la latencia
(p95 de 12 s a 83 s en GKE). Ese costo es inherente al cambio de arquitectura, no una regresión. El límite relativo
se mantiene donde tiene sentido (rag-v1 → rag-v2: solo cambia el prompt) y se agrega un tope absoluto
ligado a lo que el servicio tolera en producción.

## Ajuste del criterio 5 (16/12, después de evaluar y ANTES de calificar)

La latencia de la regla se mide **solo con la corrida 1**. En las corridas 2 y 3 el mismo prompt se repite textual
y Ollama reutiliza su procesamiento (rag-v1: 40,9 s → 14,2 s de media con el mismo largo de respuesta), algo que
ningún usuario real obtiene. **El ajuste no cambia ninguna decisión:** con las 3 corridas o con la primera sola,
rag-v2 es más rápida que rag-v1 y las dos quedan muy por debajo de 120 s.
La calidad se sigue promediando sobre las 3 corridas, como estaba fijado.
