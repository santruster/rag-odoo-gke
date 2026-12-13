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
