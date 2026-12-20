# Fonda del Fork-lor

Simulador y planificador de actividades para las Fiestas Patrias del señor Loyola
(Tarea 1 - Sistemas Operativos). Cada actividad es un nodo de un DAG y se ejecuta como
un **proceso hijo** (`fork`), respetando las dependencias y un límite de concurrencia K.

**Integrantes:** Misael Pizarro

## 1. Compilación y ejecución

Estos comandos se ejecutan en Linux con GCC y GNU Make desde la raíz del repositorio.

```bash
make
./planificador plan.txt 3   # hasta tres hijos simultáneos
make test                   # requisitos de las pruebas en la sección 5
```

> `-lpthread` se incluye porque la rúbrica lo pide en la compilación estricta.
> La concurrencia se implementa con procesos, tuberías y señales.

El segundo argumento, `K`, limita los hijos simultáneos. Acepta valores desde 1 hasta
`INT_MAX`. La variable opcional `PROB_FALLO` acepta de 0 a 100 y vale 0 por defecto.
Ambos parámetros requieren dígitos decimales sin signos, sufijos ni espacios.
Una entrada inválida detiene el programa antes de lanzar tareas.

Este ejemplo simula fallos internos en las tareas.

```bash
PROB_FALLO=10 ./planificador plan.txt 3    # 10 % de probabilidad de fallo por tarea
```

El código de salida 0 indica que terminó la simulación. Las tareas pueden haber
fallado o quedado bloqueadas. Consulta los mensajes del padre para distinguir esos
casos y el recuento final para saber cuántas actividades quedaron sin ejecutar.

El generador también permite preparar un plan grande con una semilla fija.

```bash
python3 gen_plan.py 10000 42 plan_grande.txt
./planificador plan_grande.txt 8
```

## 2. Formato de plan.txt

```
ID : nombre : tiempo_ms : dep1, dep2
```

Se acepta también `[dep1, dep2]`. Si `tiempo_ms` está vacío, se asigna un valor aleatorio
entre 100 y 5000 ms. Las líneas vacías y las que empiezan con `#` se ignoran; las líneas
malformadas, los IDs duplicados o las dependencias inexistentes generan un aviso por `stderr`.

Una tarea espera a que **todos** sus predecesores terminen bien. La lista
`[A, B, A]` requiere dos resultados y transmite cada insumo una sola vez. Si falta
un ID, la tarea que lo necesita y sus descendientes quedan bloqueados. El algoritmo
de Kahn avisa de los ciclos, incluidos los de una tarea que depende de sí misma.
En ambos casos las ramas independientes pueden completarse.

## 3. Funciones implementadas

| Función | Archivo | Descripción |
|---|---|---|
| `cargar_plan` | `parser.c` | Lee el archivo, crea el arreglo de nodos y construye el DAG. |
| `limpiar_memoria` | `parser.c` | Libera las listas de dependientes y el arreglo de nodos. |
| `iniciar_planificador` | `main.c` | Bucle principal: lanza tareas listas, espera terminaciones, propaga mensajes y aísla fallos. |
| `manejador_seremi` | `main.c` | Handler de SIGINT (Ctrl+C). |

## 4. Decisiones de diseño

- **DAG con contador de dependencias.** Cada nodo tiene `unresolved_dependencies` y una
  lista `next_tasks` de dependientes. Por cada tarea exitosa, el padre reduce en uno
  los contadores positivos de sus sucesoras. El valor 0 permite iniciar la tarea
  siempre que todas las referencias de entrada existan.
- **Parseo en 3 pasadas con tabla hash.** Contar líneas, leer datos base y enlazar
  dependencias. Un mapa ID → índice con direccionamiento abierto permite buscar cada
  referencia en tiempo constante en promedio. La detección de ciclos recorre los V
  nodos y las E aristas en O(V + E).
- **Un proceso por tarea y límite K.** El padre lanza tareas mientras `activos < K`.
  Cuando llega a K, o no hay nada nuevo que lanzar, se bloquea en `wait()`.
- **Sin busy-waiting.** La única espera del padre es `wait()` bloqueante; el `nanosleep`
  ocurre solo en los hijos para simular trabajo.
- **Estado del grafo.** Solo el padre modifica el grafo. Los hijos se comunican con él
  por tuberías. El handler de SIGINT solo escribe una
  variable `volatile sig_atomic_t` y usa `write()` (async-signal-safe). Se instala sin
  `SA_RESTART` para que `wait()` retorne con `EINTR` y el padre reaccione de inmediato.
- **Paso de mensajes con dos pipes por tarea.**
  - Hijo → padre: al terminar, la tarea escribe un mensaje acotado (100 bytes).
  - Padre → hijo: el padre acumula los mensajes de las dependencias terminadas de cada
    tarea y, antes del `fork`, los deja en un pipe que el hijo lee al iniciar (insumos
    acotados a 512 bytes). Así el mensaje de una actividad llega efectivamente a sus
    dependientes. El padre actúa de intermediario porque un hijo no puede conocer los
    pipes de procesos que aún no existen.
  - El padre guarda un descriptor de lectura por hijo activo y lo cierra al recogerlo.
    Al crear un hijo necesita además descriptores temporales para ambas tuberías.
    Conviene elegir K según los recursos disponibles.
- **Aislamiento de errores.** Si un hijo sale con código distinto de 0, solo se marcan como
  abortados sus dependientes (contador en -1). Por transitividad, sus descendientes nunca
  se lanzan. El resto del plan sigue. Al final se informa cuántas tareas no se ejecutaron.
- **Inspección de la Seremi (Ctrl+C).** El padre marca la bandera, sale del bucle, envía
  `SIGKILL` a los hijos vivos y usa `wait()` para recogerlos.
  Los hijos restauran `SIGINT` por defecto.
- **Salida y aleatoriedad.** `fflush(stdout)` antes de cada `fork` y `_exit()` en los hijos
  evitan duplicar la salida al redirigirla. Cada hijo inicializa su generador con el
  PID y la hora.

## 5. Pruebas reproducibles

`make test` ejecuta [la suite de integración](tests/test_planificador.py) con la
biblioteca estándar de Python. Para la suite completa se necesita Linux con soporte
de `pidfd`, Python 3.9 o posterior y `ps` de procps. La prueba que envía señales se
omite si Python carece de la interfaz `pidfd`. Cada plan generado usa un directorio
temporal y las ejecuciones tienen un tiempo máximo de espera.

| Caso | Qué comprueba |
|---|---|
| Plan de ejemplo y DAG de 40 tareas con semilla 42 | Cada tarea arranca una sola vez, después de sus predecesoras. La traza respeta K igual a 1, 2 y 5 en el DAG generado. |
| Dos raíces largas con K igual a 2 | Se observan dos procesos hijos reales. Tras interrumpir esos hijos por PID, se bloquean sus descendientes y termina la rama independiente. |
| Ramas que convergen y entradas repetidas | El nodo final recibe un mensaje por cada predecesor distinto, sin imponer orden a las ramas paralelas. |
| Ciclos, autodependencias e ID ausente | Solo se ejecutan las tareas que pueden resolver sus dependencias. |
| Fallo interno del 100 % | La raíz falla y sus descendientes quedan sin ejecutar. |
| Argumentos inválidos | El programa rechaza valores fuera de rango, texto parcial y desbordamientos antes del primer `fork`. |

[GitHub Actions](.github/workflows/tests.yml) repite la suite con AddressSanitizer y
UndefinedBehaviorSanitizer. La prueba de estrés de 10 000 tareas y la interrupción
manual con Ctrl+C se pueden ejecutar aparte. Los tiempos dependen de la máquina.

Para diseñar las pruebas se utilizó asistencia de IA. Por ejemplo, se reprodujo
que el programa aceptaba `K=2x` y que un mismo ID repetido producía insumos
duplicados. La suite comprueba ahora ambos casos mediante la salida del ejecutable.

## Qué aprendí

Aprendí a distinguir entre una tarea que todavía espera a su predecesora y una que nunca podrá ejecutarse. Una dependencia ausente debe bloquear a sus descendientes, pero dejar avanzar a las ramas independientes. Las pruebas también verifican que el límite de procesos se respete durante la ejecución.

El código propio se distribuye con [licencia MIT](LICENSE).
