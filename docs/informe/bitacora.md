# Bitácora de mediciones (insumo para el informe)

Cada entrada: fecha, entorno, qué se midió y el resultado tal cual salió.

## 2026-12-13 — Local (WSL, i7-1165G7 4 núcleos físicos, Docker Compose, qwen2.5:3b + bge-m3 en Ollama 0.40.18)

### Huella del corpus (pregunta 1 del docente)
- Dos corridas de `ingest` seguidas: **mismo `corpus_hash`** `0c13d27a5fd102cf7a2354a659869d8502691927e420d7a85e9b13f6143951c1`,
  `same_as_previous: true`, sin páginas agregadas, quitadas ni cambiadas.
- Commit de referencia `odoo/documentation@18.0`: `956dc6e45fe64ab4bf64e1b2ec3bdeeac468b9a4`.
- 71 páginas, igual que la PoC y que la reproducción del docente.

### Indexación
- 426 fragmentos (igual que la PoC), 165,9 palabras promedio, 1024 dimensiones.
- **433,9 s** contra 375 s de la PoC (+16 %). Diferencias: ahora corre en un contenedor, pasa por el nginx y Ollama
  sirve como servicio con dos modelos cargados. El costo de indexar sigue siendo de minutos, lo que confirma que conviene un Job separado.

### Versión rag-v1 (10 preguntas de la PoC, 1 corrida, imagen previa al set de 25)
- Recuperación: página correcta en el top 3 **7/7**, fragmento con la evidencia **2/6**, MRR **0,929**.
  Idéntico a la PoC (7/7, 2/6, 0,93): el pipeline nuevo reproduce al viejo.
- Fuera de alcance: 2/2 rechazadas **por umbral en 0,1 s**, sin llamar al LLM (top1 de q08 = 0,467).
- Cercana (q10, Compras): **no** se rechazó, igual que en la PoC. Es el objetivo de rag-v2.
- Cita la página correcta en 3/7 válidas.
- Latencia: media 22,4 s y p95 35,4 s en total; válidas + cercana: media 28,0 s y p95 35,7 s.
- Respuesta de ejemplo (anticipo del 30 %): correcta y con la cita [1], pero dice "siguiendo el ejemplo proporcionado
  en el contexto [1]" y arma 10 pasos (265 tokens) cuando el prompt pide 6 oraciones. Es exactamente lo que ataca rag-v2.

### Infra / CI
- `bootstrap-gcp.sh` encontró un pool WIF de las clases cuya condición solo admitía otro repo: `publish` falló en `auth`.
  Se corrigió la condición y el script ahora lo detecta y frena con un mensaje.
- gcloud de Windows en el PATH de WSL: sirve para el bootstrap, no para kubectl/GKE. Se instaló el de Linux.

## 2026-12-13 — GKE, primer deploy (deploy.yml, 1 réplica de Ollama, monitoreo activado)
- Workflow completo: terraform 9m55s + helm 8m01s, sin errores en el primer intento.
- Nodos: 1 `ollama` (e2-standard-4 spot) + 1 `system` (e2-standard-2). Todo entró en un solo nodo `system`.
- **Arranque en frío de ollama-0** (nodo ya existente, PVC nuevo):
  creado 15:30:32 → programado 15:30:34 (2 s) → sandbox listo 15:30:45 (11 s, adjuntar disco)
  → init terminado 15:32:10 (85 s: bajar la imagen ollama/ollama + **12 s para descargar los 3,1 GB de modelos**)
  → Ready 15:32:19 (9 s de precalentamiento de los dos modelos). **Total: 107 s.**
- Conclusión: dentro de GCP, la descarga de modelos (~250 MB/s) no es el cuello de botella: lo es la imagen de Ollama.
  Falta medir el aprovisionamiento de un nodo spot nuevo (réplica 2) y el arranque en tibio (PVC conservado).
- rag-api en 0/1, como estaba previsto: sin versión activa, `/healthz` devuelve 503.
- Primer `ingest` en GKE: Workload Identity autenticó, pero la escritura falló con
  "Bucket does not exist". Causa: gcsfs consulta los metadatos del bucket (storage.buckets.get), que
  `storage.objectAdmin` no incluye; el 403 se reporta como "no existe". Arreglo: `roles/storage.legacyBucketReader`
  sobre ese bucket (agregado al bootstrap) y no llamar a makedirs en almacenamiento de objetos.

## 2026-12-13 — GKE, primera pasada con el set de 25 (1 corrida, e2-standard-4 spot, qwen2.5:3b)
| | baseline `v20261213_161434` | rag-v1 `v20261213_161807` |
|---|---|---|
| Página correcta en top 3 / fragmento correcto / MRR | – | **15/15** / 10/15 / **0,967** |
| Válidas en las que se abstuvo (debería ser 0) | **6/15** | 0/15 |
| Fuera de alcance rechazadas | 3/5 | **5/5** |
| Cercanas rechazadas | 0/5 | 1/5 |
| Cita la página correcta (válidas) | – | **3/15** |
| Latencia media / p95, todas | 6,7 / 11,6 s | 43,2 / 79,6 s |
| Latencia media / p95, válidas + cercanas | 7,4 / 11,6 s | **51,9 / 83,2 s** |
| Tiempo de evaluación (1 corrida, 25 preguntas) | 166,5 s | 1079,7 s |

- RAG en GKE vs la laptop: 51,9 s contra 28,0 s de media = **1,85×** (se esperaba de 1,5 a 2× por tener 2 núcleos físicos contra 4).
- baseline: su prompt le permite abstenerse y lo hace en 6 válidas; las que contesta hay que calificarlas
  (en la PoC inventaba procedimientos).
- rag-v1: la recuperación es muy buena, pero **cita la página correcta solo en 3/15** y rechaza **1/5 cercanas** → foco de rag-v2.
- Fuera de alcance: las 5 rechazadas por el umbral.
- Proyección del miércoles: 3 corridas de rag-v1 ≈ 54 min; con las 3 versiones en paralelo (una por réplica) ≈ 1 h.

## 2026-12-13 — GKE, indexación y calibración (preguntas 3 y 5 del docente)
- `ingest` en GKE: **mismo corpus_hash que en la laptop** (`0c13d27a…`): el corpus es reproducible entre entornos.
- `build_index` en GKE: **544,9 s** (laptop: 433,9 s → 1,26×; los embeddings sufren menos que la generación).
- **/ask de a una consulta (rag-v1, 5 válidas):** 71,8 / 51,4 / 42,9 / 48,5 / 43,6 s → media 51,6 s, máx 71,8 s.
  Tokens generados 93 a 234: la latencia depende sobre todo del largo de la respuesta y del prompt (~1100 tokens de contexto).
- **num_thread** (3 prompts cortos, num_predict 128):
  | num_thread | generación | prompt | s por respuesta |
  |---|---|---|---|
  | por defecto | 9,7 tok/s | 59,1 tok/s | 10,5 |
  | 2 | 9,7 tok/s | 52,7 tok/s | 10,9 |
  | 4 | **12,9 tok/s** | 60,1 tok/s | 8,8 |
  Ollama usa por defecto los núcleos físicos (2 en un e2-standard-4). **Decisión: num_thread = 4 en el protocolo común**,
  fijado antes de la evaluación oficial. Las versiones de hoy (sin num_thread) son preliminares.
- **Memoria real del contenedor ollama** (kubectl top, cAdvisor): 3450 Mi en reposo con los dos modelos;
  3679 Mi después de 5 respuestas RAG (CPU 1964m mientras genera). El docente midió 2,4 + 1,2 GB con `ollama ps`.
  **Decisión:** request 4,5 Gi (3679 × 1,2); el límite sigue en 6 Gi hasta medir el pico bajo concurrencia (viernes).
  La columna de RAM de la PoC (0,04 GB) estaba mal: medir el contenedor resuelve la pregunta 3.
- **Nodos con todo desplegado:** ollama 6425 Mi (46 %); system **3425 Mi (56 %)**, CPU 14 %:
  la API, Postgres, el monitoreo y los Jobs entran en un solo e2-standard-2.
- **Umbral de la alerta de latencia:** se mantiene p95 > 120 s durante 10 min. Una consulta sola tarda ≤ 72 a 83 s (p95);
  con la cola máxima por réplica (1 en curso + 1 esperando) el peor caso es ~2× ≈ 160 s. Superar 120 s de p95 sostenido
  indica cola persistente, no una consulta larga. El timeout de 300 s hacia Ollama cubre ese peor caso.
- **Destroy** (destroy.yml): backup de PostgreSQL a GCS → desinstalar charts y borrar PVC → terraform destroy
  → control de discos huérfanos: **12m06s**, todo en verde en el primer intento.
- Sesión completa (deploy → jobs → calibración → destroy): ~2 h 50 min de clúster encendido.

## 2026-12-14 — Prueba de `grade` con las versiones locales del domingo
- **El puntaje sugerido (datos clave literales) falla en los dos sentidos:**
  - q03 (rag-v1): sugería 0 porque el modelo dijo "Cantidades entregadas" en vez de "Facturar lo entregado"
    (es un sinónimo; vale 1). → Agregar alternativas con "/" en datos_clave.
  - q06 (rag-v1): sugería 2 (estaban los 3 datos literales), pero **mezcla la página de 2 pasos con la de 3 pasos**:
    nombra la opción "Empaquetar artículos… (2 pasos)", que no existe, y promete una "zona de empaquetado" que solo
    crea la configuración de 3 pasos. Vale 1. El top 3 traía un fragmento de `delivery_three_steps.html`.
  - Conclusión: la rúbrica humana es necesaria; la sugerencia solo acelera.
- **Hallazgo nuevo (recuperación):** páginas casi gemelas (2 pasos / 3 pasos, FIFO / FEFO) contaminan la respuesta
  aunque la página correcta esté en el top 1. Variante del hallazgo 5 de la PoC. Trabajo futuro: máx. N fragmentos
  por página, o filtrar el contexto por la página del top 1.
- q03 sin RAG (baseline): inventa "modificar la cantidad facturada en las facturas existentes". Ejemplo para la sección de ética.
- `criterios-calificacion.md`: 6 reglas fijadas antes de la evaluación oficial (regla 3: instrucción que lleva a algo
  inexistente → máximo 1).
- **finalize (borrador, versiones locales del domingo, 7 válidas, 1 corrida):** baseline 0,14 → rag-v1 0,86;
  los 5 criterios ✓ → rag-v1 REEMPLAZA (mejoran 5 preguntas, empeoran 0; rechazos 1 → 2; p95 35,7 s ≤ 120 s).
  Ojo al comparar con la PoC (sections 1,57): ahora se califica con las reglas escritas (la regla 3 baja los "casi
  correctos" a 1) y ninguna respuesta de rag-v1 llegó a 2. Con 1 corrida, la variación es 0 y el criterio 2 se cumple
  trivialmente: el miércoles, con 3 corridas, se mide de verdad.

## 2026-12-16 — GKE, evaluación oficial (3 réplicas, una versión por réplica, 3 corridas, num_thread 4)
| | baseline `v20261216_195654` | rag-v1 `v20261216_195659` | rag-v2 `v20261216_195702` |
|---|---|---|---|
| Evaluación total / por corrida | 522 s / 183, 168, 172 | 1426 s / 854, 286, 285 | 1350 s / 821, 266, 263 |
| Recuperación (página / fragmento / MRR) | – | 15/15 / 10/15 / 0,967 | 15/15 / 10/15 / 0,967 |
| Cita la página correcta (por corrida) | – | 3, 2, 2 de 15 | **12, 13, 13 de 15** |
| Fuera / cercanas rechazadas (por corrida) | (ver finalize) | 5/5 y 1/5 | 5/5 y 1/5 |
| Latencia corrida 1, válidas + cercanas (media) | 8,1 s | 40,9 s | 39,2 s |
| Latencia corridas 2 y 3 (media) | 7,3 / 7,5 s | 14,2 / 14,2 s | 13,2 / 13,0 s |
| Respuestas idénticas 1-2 / 1-3 / 2-3 | 17 / 16 / 22 de 25 | 8 / 8 / **25** de 25 | 14 / 14 / **25** de 25 |
| Respuestas distintas a calificar | – | 42 | 36 |

- **rag-v2 cumple el objetivo de citas** (de 2-3/15 a 12-13/15), pero **no mejora las cercanas** (1/5 en las dos).
- **Caché de prompts:** las corridas 2 y 3 de las versiones RAG tardan ~1/3 (el procesamiento del prompt de ~1050
  tokens desaparece; queda casi solo la generación: ~155 tokens / 12,9 tok/s ≈ 12 s) y dan texto idéntico entre sí,
  distinto de la corrida 1. Ollama informa igual el total de prompt tokens (1043,8 en las 3 corridas), así que esa
  columna no sirve para detectarlo. El mecanismo interno no se inspeccionó: lo que se afirma es el efecto medido.
- **Consecuencia para la pregunta 2 del docente:** temperatura 0 + seed fija NO garantiza la misma respuesta;
  un prompt procesado desde cero y uno reutilizado difieren numéricamente y eso cambia el texto (rag-v1: solo
  8/25 iguales entre la corrida 1 y las demás). Repetir corridas sí era necesario.
- **Decisiones:** latencia de la regla solo sobre la corrida 1 (ver criterios-calificacion.md, no cambia decisiones);
  k6 manda cada consulta con un sufijo único para no medir el caché.
- Latencia en frío con num_thread 4: 40,9 s (rag-v1) contra 51,9 s del domingo sin num_thread → −21 %.
- Bug del resumen de `eval_parallel.sh` (comillas escapadas dentro de `python3 -c '...'`): movido a `scripts/job_summary.py`.

## 2026-12-17 — Calificación y regla de reemplazo (74 respuestas distintas)
| Versión | Rúbrica (por corrida) | Variación | Completas | Fuera / cercanas | Cita OK | Latencia corrida 1 media / p95 |
|---|---|---|---|---|---|---|
| baseline `v20261216_195654` | 0,07 (0,07; 0,07; 0,07) | 0,00 | 0 | 3 / 0 | – | 8,1 / 13,0 s |
| rag-v1 `v20261216_195659` | 1,07 (1,07; 1,07; 1,07) | 0,00 | 2 | 5 / 1 | 2,3 | 40,9 / 58,1 s |
| rag-v2 `v20261216_195702` | 1,09 (1,13; 1,07; 1,07) | 0,07 | 3 | 5 / 1 | 12,7 | 39,2 / 55,1 s |
- rag-v1 vs baseline: **REEMPLAZA** (Δ +1,00; mejoran 13, empeoran 0; rechazos 3 → 6; p95 58,1 s ≤ 120 s).
- rag-v2 vs rag-v1: **NO reemplaza** (Δ +0,02 < 0,2 y < 2 × 0,07; mejoran 3, empeoran 2).
- **Ganadora: rag-v1 `v20261216_195659`.** Reporte: `gs://…/reports/finalize_20261217_222709.md`.
- rag-v2 multiplica por 5 las citas correctas sin cambiar la exactitud: la regla (fijada antes) mide exactitud.
  No se modifica después de ver el resultado; las citas como criterio quedan para una próxima evaluación.
- Pendiente: sincronizar la base y activar rag-v1 el viernes (`run-job.sh finalize … --activate`).

## 2026-12-18 — GKE, matriz de carga, arranques y alerta (versión activa: rag-v1)
Datos: `data/carga_20261218_234217.csv` (matriz), `data/carga_20261219_011848.csv` (repetición 1 réplica),
`data/arranques_*.csv`. Celdas de 5 min, k6 dentro del clúster, cada pregunta con un sufijo único.

| Réplicas × concurrencia | ok | % 503 | p50 / p95 | respuestas/min | memoria máx. ollama |
|---|---|---|---|---|---|
| 1 × 1 (**contaminada**: se superpuso con la demo de abstención) | 4 | 63,6 | 73,1 / 105,0 s | 0,69 | 3787 Mi |
| 1 × 2 | 6 | 0 | 107,8 / 152,1 s | 1,00 | 3996 Mi |
| 1 × 5 | 6 | 96,4 | 114,7 / 174,8 s | 0,94 | 4162 Mi |
| 1 × 10 | 5 | 98,8 | 115,0 / 212,2 s | 0,78 | 4256 Mi |
| 2 × 1 | 8 | 0 | 39,5 / 58,6 s | 1,48 | 4255 Mi |
| 2 × 2 | 20 | 0 | 26,4 / 64,8 s | 3,72 | 4353 Mi |
| 2 × 5 | 19 | 74,0 | 67,6 / 125,0 s | 2,88 | 4566 Mi |
| 2 × 10 | 20 | 94,2 | 64,1 / 111,2 s | 2,96 | 4659 Mi |
| 3 × 1 | 10 | 0 | 27,2 / 58,2 s | 1,95 | 4689 Mi |
| 3 × 2 | 20 | 0 | 30,0 / 59,5 s | 3,85 | 4689 Mi |
| 3 × 5 | 39 | 0 | 35,7 / 104,4 s | 6,15 | 4714 Mi |
| 3 × 10 | 37 | 85,5 | 52,8 / 91,3 s | 6,25 | 4761 Mi |
| **repetición** 1 × 1 (al final, caché caliente) | 11 | 0 | 18,4 / 69,0 s | 2,12 | 4815 Mi |
| **repetición** 1 × 2 (al final, caché caliente) | 14 | 0 | 43,4 / 61,3 s | 2,59 | 4891 Mi |

- 0 errores en las 14 celdas: todo lo que no se atiende se rechaza con 503 inmediato (control de admisión OK).
  Aparecen 503 exactamente cuando la concurrencia supera 2 por réplica (1 × 5, 2 × 5, 3 × 10; 3 × 5 = 5 ≤ 6 → 0 %).
- **Confusión por caché de prefijos:** la misma celda 1 × 2 dio 1,00 resp/min al principio (caché fría) y 2,59 al final
  (caché caliente). El sufijo único evita repetir prompts exactos, pero las 20 preguntas base comparten
  instrucciones + contexto, y Ollama parece reutilizar ese prefijo. El orden de la matriz (1 → 2 → 3 réplicas) mezcla
  más réplicas con más caché: la escala "en frío" 0,9 → 6,2 (×6,9) está inflada; con caché caliente, 1 réplica da
  ~2,6 resp/min y 3 réplicas ~6,2 (×2,4, cerca de lineal). Diseño correcto a futuro: reiniciar los pods
  (o usar preguntas sin contexto compartido) antes de cada celda, o aleatorizar el orden.
- **Memoria pico bajo carga: 4891 MiB** → límite = 4891 × 1,25 ≈ 6114 MiB ≈ los 6 GiB fijados (se confirma); request 4,5 GiB.
- **Arranques con nodo spot nuevo (frío, PVC nuevo):** ollama-1 206 s (nodo 98 s), ollama-2 226 s (nodo 128 s).
- **Arranque "tibio" (PVC conservado):** el autoscaler ya había quitado los nodos → ollama-1 225 s (nodo 105 s),
  ollama-2 230 s (nodo 107 s). Casi igual que en frío: conservar el PVC solo ahorra los ~12 s de descarga de modelos;
  el costo está en el nodo nuevo (~100-130 s) y en bajar la imagen de Ollama (~90 s).
- Demo de abstención (10 min, 2 VU, preguntas fuera de alcance): 91 respuestas, todas abstenciones; se superpuso con
  la primera celda (de ahí 17 503 y latencias de 80 s: algunas preguntas fuera de alcance pasan el umbral y van al LLM).
