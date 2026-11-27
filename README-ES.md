# GybinScript — Manual de Uso

[![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/katsu-def/GybinScript)

> **Versión:** 1.8  
> **Extensión de archivos:** `.gbn`  
> **Intérprete:** `Core/Gybin` \ `/usr/bin/Gybin`
> **Ejecución:** `Gybin (Dirección de archivo: Mi_script.gbn)`

> ! Tambien puedes declarar el interprete en la primera linea de tu código y ejecutarlo como cualquier programa. (Solo en linux) Ej: 

```gbn
#!/usr/bin/Gybin -- Dirección del parser

$print("Hola!") 
```

```bash
chmod +x Mi_script.gbn
./Mi_script.gbn
```

### Instalación

```bash
bash setup               # menú interactivo: instalar / desinstalar   (Linux y Termux)
bash setup install -y    # o directo, sin confirmaciones
bash setup uninstall
```

Un solo script para los dos entornos; detecta en cuál está:

| | Linux | Termux |
|---|---|---|
| Se instala en | `/opt/GybinScript` (pide `sudo` solo) | `$PREFIX/opt/GybinScript` (sin root) |
| Comando `Gybin` | `/usr/bin/Gybin` -> el binario oficial `Core/Gybin` (usa `Core/Source/Gybin.py` si el binario no puede ejecutarse, p. ej. en ARM) | `$PREFIX/bin/Gybin` -> `Core/Source/Gybin.py` con el Python de Termux |
| Archivos `.gbn` | Se registran como tipo de archivo con su ícono, y "abrir con GybinScript" | Solo si hay un escritorio (Termux:X11 …) |

- Desinstalar solo actúa cuando GybinScript está instalado en su carpeta de destino: entonces la elimina, junto con el lanzador de `bin` y la integración con el escritorio. En la carpeta instalada queda una copia del instalador: `bash /opt/GybinScript/setup uninstall`.
- En Termux ejecuta `bash setup` desde el almacenamiento propio de Termux, no desde `/sdcard` (Android lo monta `noexec`).

---

## Índice

1. [Introducción](#1-introducción)
2. [Ejecución desde consola](#2-ejecución-desde-consola)
3. [Tipos de datos](#3-tipos-de-datos)
4. [Variables y constantes](#4-variables-y-constantes)
5. [Comentarios](#5-comentarios)
6. [Operadores](#6-operadores)
7. [Funciones](#7-funciones)
8. [Clases](#8-clases)
9. [Herencia](#9-herencia)
10. [Enums](#10-enums)
11. [Arrays](#11-arrays)
12. [Diccionarios](#12-diccionarios)
13. [Estructuras de control](#13-estructuras-de-control)
14. [Manejo de errores](#14-manejo-de-errores)
15. [Punteros](#15-punteros)
16. [Eventos](#16-eventos)
17. [Módulos e importaciones](#17-módulos-e-importaciones)
18. [Gestión de memoria](#18-gestión-de-memoria)
19. [Funciones nativas (built-ins)](#19-funciones-nativas-built-ins)
20. [Biblioteca estándar (stdutils)](#20-biblioteca-estándar-stdutils)
21. [Compilación a ejecutable](#21-compilación-a-ejecutable)
22. [Advertencias y análisis estático](#22-advertencias-y-análisis-estático)
23. [Reglas y buenas prácticas](#23-reglas-y-buenas-prácticas)

---

## 1. Introducción

GybinScript es un lenguaje de scripting de tipado estático e interpretado, con gestión de memoria controlada. Está diseñado para ser expresivo y predecible: todas las variables deben declararse con tipo, los bloques se cierran con `end`, y el signo `$` es el prefijo obligatorio para leer o modificar cualquier variable o llamar a cualquier función.

---

## 2. Ejecución desde consola

```bash
Gybin mi_script.gbn [opciones]
```

### Opciones disponibles

| Flag | Descripción |
|------|-------------|
| `--sm` | Muestra el estado de memoria al finalizar la ejecución |
| `--pr` | Imprime automáticamente todos los valores devueltos por `return` |
| `--t` | Muestra el tiempo de ejecución |
| `--tr` | Muestra cada línea ejecutada en lugar de la salida normal |
| `--c` | Compila el script a un ejecutable — ver [§21](#21-compilación-a-ejecutable). **No** ejecuta el script |
| `--fc` | Compila el script incondicionalmente, aunque tenga errores — ver [§21](#21-compilación-a-ejecutable) |
| `--n NOMBRE` | Nombre personalizado para el ejecutable compilado (solo con `--c`/`--fc`) |
| `--ad RUTA[=DESTINO]` | Empaqueta un archivo/carpeta extra en el ejecutable; se puede repetir (solo con `--c`/`--fc`) |
| `--i RUTA_ICONO` | Ícono para el ejecutable compilado (solo con `--c`/`--fc`) |
| `--w` | Activa los mensajes de advertencia (análisis estático) |
| `--nc` | Suprime toda salida estándar (los errores siguen mostrándose) |
| `--nch` | Desactiva el caché en esta ejecución: las funciones `#onready` siempre se ejecutan y `$preload` siempre lee del disco — ver [§7](#funciones-en-caché-onready-func) y [§18](#caché-y---nch) |
| `--nstdu` | No importa `stdutils.gbn` automáticamente — ver [§20](#20-biblioteca-estándar-stdutils). Con `--c`/`--fc` es **permanente**: el programa compilado nunca la importa y no la incluye |

### Ejemplo

```bash
Gybin juego.gbn --sm --w --t
```

---

## 3. Tipos de datos

GybinScript tiene seis tipos primitivos y dos tipos de colección:

| Tipo | Descripción | Ejemplo |
|------|-------------|---------|
| `int[B]` | Entero con tamaño de bits máximo B | `20` |
| `float[B]` | Decimal con tamaño de bits máximo B | `3.1416` |
| `str[N]` | Cadena con tamaño máximo de caracteres N | `"Carlos"` |
| `bool` | Booleano | `true` / `false` |
| `any` | Sin restricción de tipo | — |
| `NULL` | Valor nulo / ausencia de valor | `NULL` |
| `array[T,...]` | Lista tipada de elementos | `[1, 2, 3]` |
| `dict[V,...]` | Diccionario tipado de valores | `{"a": 1}` |
| `ptr` | Puntero/referencia a otra variable, constante, función, clase o evento; se puede acotar con `ptr[tipos_de_destino][tipos_de_dato]` (ver [§15](#15-punteros)) | `$$hp` |

**Coerciones automáticas:**
- Un `int` asignado a un `float` se convierte automáticamente a `float`.
- Un `float` sin parte decimal asignado a un `int` se convierte a `int`.
- Un `float` con decimales asignado a un `int` produce un error de tipo.

```gbn
var age: int = 20
var pi: float = 3.1416
var alive: bool = true
var name: str[16] = "Carlos"

$print($age)
$print($pi)
$print($alive)
$print($name)
```

### Ancho de bits para `int` / `float`

Ambos tipos numéricos usan 64 bits por defecto. En lugar de introducir nombres de tipo separados para anchos más pequeños, se reutiliza la misma sintaxis de tamaño `[N]` que ya usa `str` para elegir un ancho más angosto:

```gbn
var entero: int[16] = 1000       -- int con signo de 16 bits: -32768..32767
var decimal: float[32] = 3.14    -- float de 32 bits (IEEE-754 precisión simple)
var otro: float [32] = 2.71      -- también se acepta un espacio antes del corchete
```

| Tipo | Anchos válidos |
|------|-----------------|
| `int[B]` | 8, 16, 32, 64 |
| `float[B]` | 16, 32, 64 |

Un valor que no cabe en el ancho declarado es un error inmediato, con una sugerencia de un ancho que sí lo contendría:

```gbn
var pequeno: int[8] = 500  -- error: no cabe en un int con signo de 8 bits (rango -128..127). Usa int[16] o mayor.
```

**La coerción entre `int` y `float` requiere que los anchos coincidan.** Una conversión implícita int <-> float (ver "Coerciones automáticas" arriba) solo ocurre cuando ambos lados tienen el *mismo* ancho de bits declarado — o cuando ninguno de los dos especifica uno (ambos usan 64 por defecto):

```gbn
var flotante: float = 3.14
var entero: int[32] = $flotante   -- Error: la coerción requiere anchos iguales (64 vs 32)

var flotante32: float[32] = 3.14
var entero32: int[32] = $flotante32  -- OK: ambos son de 32 bits
```

Esto aplica igual a constantes y a parámetros/tipos de retorno de funciones:

```gbn
func sum(a: int[16], b: int[16]) -> int[16]
    return a + b
end
```

Los tipos de elemento de `array`/`dict` nunca rastrean un ancho de bits específico — `array[int]` acepta valores `int` de cualquier ancho mezclados entre sí, ya que un contenedor no tiene una anotación de tipo por elemento propia. Escribir `array[int[16]]` se rechaza por ser ambiguo (no queda claro a qué elementos aplicaría); usa un `array[int]` simple en su lugar.

### f-strings

Los literales de cadena con prefijo `f` soportan interpolación `{expresión}`, incluyendo especificadores de formato y conversiones:

```gbn
var name: str = "Ana"
$print(f"Hola {$name}!")
$print(f"{3.14159:.2f}")   -- 3.14
```

---

## 4. Variables y constantes

### Declaración de variables

La sintaxis básica es `var nombre: tipo = valor`. El signo `$` se usa para leer o modificar la variable después de declararla.

```gbn
var hp: int = 100
$hp = 50
```

### Tamaño en el nombre (shorthand)

Puedes especificar el tamaño máximo directamente en el nombre de la variable en lugar de en la anotación:

```gbn
var buffer[128]: str = "hola"
```

### Tipos múltiples

Una variable puede aceptar más de un tipo separando con comas. Se recomienda usarlos con moderación:

```gbn
var dato: int,str = 10
$dato = "texto"
```

### Constantes

Las constantes se declaran con `const` y no pueden ser reasignadas:

```gbn
const MAX_HP: int = 200
```

Intentar modificar una constante produce un error de tipo (`Immutable constant`).

### `#onready`

El modificador `#onready` declara una variable antes de que el programa comience a ejecutarse, útil para inicialización anticipada de dependencias:

```gbn
#onready var config: str[64] = "default"
```

Cuando se usa también se evitan reasignaciones de un mismo valor.

> `#onready` también se puede poner antes de una función, donde en cambio guarda en caché sus resultados — ver [Funciones en caché](#funciones-en-caché-onready-func).

### `#reserved`

`#reserved` se usa para declarar elementos de un script privados, es decir, no pueden usarse fuera del script donde se declaró:

```gbn
#reserved var critico: bool = false
```

### `#public`

`#public` es la contraparte de `#reserved` en cuanto a legibilidad. No cambia nada — una variable, función o clase ya es pública por defecto — existe solo para poder declarar esa intención explícitamente en el código:

```gbn
#public var vida: int = 100
```

### `#inmutable`

`#inmutable` se comporta como `const` para asignación directa — `$nombre = valor` lanza el mismo error que una constante — pero a diferencia de un `const` real, su valor **sí** puede cambiarse indirectamente a través de un [puntero](#15-punteros):

```gbn
#inmutable var x: int = 5
$x = 10              -- error: 'x' es #inmutable

var p: ptr = $$x
$p.value = 99         -- OK — x ahora es 99
```

Un `const` verdadero permanece completamente bloqueado incluso a través de un puntero; `#inmutable` es la versión que permite esa única vía de escape deliberada.
También permite que su valor cambie, unicamente si su valor actual es `NULL`; permitiendo así cargar valores de dependencias en constantes sin recibir un error de cambio de valores a una constante. 

### `NULL` como valor vacío

`NULL` representa la ausencia de valor. Los objetos y variables complejas se declaran con `NULL` cuando aún no tienen contenido definitivo:

```gbn
var name: str[32] = NULL
var hp: int = NULL
```

> ! El intérprete ignora objetos con valor `NULL` hasta que se les asigna uno. En arrays y dicts, es mejor inicializar con `[]` o `{}` en lugar de `NULL` si planeas agregar elementos de inmediato.

---

## 5. Comentarios

### Comentario de línea

Comienza con `--` y se extiende hasta el final de la línea:

```gbn
var x: int = 5 -- esto es un comentario
```

### Comentario de bloque

Se delimita con `!*` al inicio y `!*` al cierre. Puede abarcar múltiples líneas:

```gbn
!* Este es un comentario
   de varias líneas !*
```

> Los comentarios de bloque no anidados: el segundo `!*` cierra el bloque abierto por el primero.

---

## 6. Operadores

### Aritméticos

| Operador | Operación |
|----------|-----------|
| `+` | Suma |
| `-` | Resta |
| `*` | Multiplicación |
| `/` | División |
| `%` | Módulo |
| `**` | Potencia |

### Comparación

| Operador | Significado |
|----------|-------------|
| `==` | Igual |
| `!=` | Distinto |
| `<` | Menor que |
| `<=` | Menor o igual |
| `>` | Mayor que |
| `>=` | Mayor o igual |

### Lógicos

| Operador | Significado |
|----------|-------------|
| `and` | Y lógico |
| `or` | O lógico |
| `not` | Negación |
| `is`| Comparación de datos |

`and` y `or` **hacen cortocircuito**: los operandos se evalúan de izquierda a derecha y la evaluación se detiene en cuanto se conoce el resultado, así que una guarda como `if $len($a) > 0 and $a[0] == 1` es segura con un array vacío. El resultado siempre es un `true`/`false` simple.

### Asignación compuesta

```gbn
$x += 5
$x -= 2
$x *= 3
$x /= 4
```

---

## 7. Funciones

### Declaración

```gbn
func nombre(param1: tipo, param2: tipo) -> tipo_retorno
    -- cuerpo
end
```

El tipo de retorno es obligatorio. Usa `NULL` si la función no retorna nada:

```gbn
func saludar(nombre: str[32]) -> NULL
    $print("Hola " + $nombre)
end
```

### Función con retorno

```gbn
func add(a: int, b: int) -> int
    return $a + $b
end

var result: int = $add(10, 20)
$print($result)
```

### Llamada a funciones

Todas las llamadas deben ir precedidas de `$`:

```gbn
$saludar("Carlos")
$print($multiply($result, 2))
```

### Anchos de bits explícitos en parámetros y tipos de retorno

`int[N]`/`float[N]` (ver [§3](#3-tipos-de-datos)) también funcionan en firmas de función:

```gbn
func sum(a: int[16], b: int[16]) -> int[16]
    return $a + $b
end
```

> ! La misma regla de coincidencia de anchos aplica a los argumentos: quien llame pasando una variable declarada con un ancho explícito distinto al del parámetro necesita convertirla explícitamente primero.

### Varias subnotaciones en un parámetro

Cualquier anotación que admita una lista separada por comas entre corchetes se puede usar directamente en un parámetro, en la declaración de un evento o en un tipo de retorno — las comas dentro de `[...]` nunca separan parámetros:

```gbn
func describir(items: array[int, str], limites: dict[int, float], destino: ptr[var, const][int, float]) -> array[int, str]
    return $items
end

event cambio(valores: array[int, str], quien: ptr[func, var])
```

En un parámetro resto (`!`) el texto tras `:` es normalmente el tipo de **cada elemento** (`!resto[4]: int`); para admitir varios tipos de elemento se escribe el tipo completo del array: `!resto[4]: array[int, str]`.

### Funciones en caché (`#onready func`)

Poner `#onready` antes de una función guarda sus resultados en caché: la primera llamada con un conjunto de argumentos ejecuta el cuerpo, y cualquier llamada posterior con exactamente los mismos argumentos devuelve el resultado guardado sin volver a ejecutarlo.

```gbn
#onready func cuadrado(n: int) -> int
    $print("calculando...")
    return $n * $n
end

$print($cuadrado(4))   -- calculando... / 16
$print($cuadrado(4))   -- 16 (desde el caché)
$print($cuadrado(5))   -- calculando... / 25
```

- Cada conjunto distinto de argumentos tiene su propio resultado guardado.
- En un método de clase, cada instancia tiene su propio caché.
- Una llamada en caché no repite los efectos secundarios de la función (impresiones, escritura de archivos...), así que encaja en funciones que devuelven el mismo resultado para los mismos argumentos.
- Ejecuta con `--nch` para desactivar el caché por completo en esa ejecución.

### Parámetros resto (`!`)

Un parámetro cuyo nombre empieza con `!` junta los argumentos que recibe en un array:

```gbn
func sumar(!valores[10]: int) -> int
    var total: int = 0
    for n in $valores
        $total += $n
    end
    return $total
end

$print($sumar(1, 2, 3, 4))   -- 10
$print($sumar())             -- 0
```

- `[10]` (opcional) define cuántos valores puede contener, y `: int` (opcional) el tipo de cada uno — las mismas reglas que `array[int][10]`.
- Una función solo puede tener un parámetro `!`, y debe ser el último. Los parámetros anteriores reciben sus argumentos primero, y el parámetro `!` junta el resto:

```gbn
func reporte(titulo: str, !lineas: str) -> NULL
    $print($titulo)
    for linea in $lineas
        $print(" - " + $linea)
    end
end

$reporte("Log", "iniciado", "cargado", "listo")
```

### Parámetros con nombre (`?`)

Un parámetro marcado con `?` se rellena por nombre al llamar a la función, escrito como `$nombre=valor`:

```gbn
func set_modulate(?r: float, ?g: float, ?b: float, a: float) -> color
    return $color($r, $g, $b, $a)
end

var c: color = $set_modulate(1.0, $r=0.6, $g=0.3, $b=0.9)
```

- El `$` antes del nombre es obligatorio.
- Solo los parámetros marcados con `?` se pueden dar por nombre; usar un nombre que no coincide con ninguno es un error.
- Un parámetro `?` que no se entrega queda en `NULL`.
- Los constructores de clase funcionan igual: si `init` declara `?hp: int`, entonces `$Player($hp=50)` lo rellena.
- Los parámetros con nombre también funcionan en llamadas a métodos (`$jugador.curar($cantidad=5)`) y a través de `ptr.call(...)`.

### Parámetros resto con nombre (`?!`)

Combinar ambas marcas crea un parámetro con nombre que junta un array. A diferencia de un `!` simple, una función puede declarar varios parámetros `?!`, ya que cada uno se rellena por nombre con su propio array:

```gbn
func grupos(?!a: int, ?!b: int) -> NULL
    $print($a)   -- [1, 2, 3]
    $print($b)   -- [4, 5]
end

$grupos($a=[1, 2, 3], $b=[4, 5])
```

Un parámetro `!` simple no se puede combinar con parámetros `?!` en la misma función.

### Función principal (`init`) y `run`

La palabra clave `run` ejecuta la función `init()` definida en el ámbito global. Esta es la forma estándar de estructurar el punto de entrada de un programa:

```gbn
func init() -> NULL
    $print("Inicio del programa")
end

run
```

> La función `init()` dentro de una clase es el constructor de esa clase, y no choca con la `init()` global porque se usan en contextos distintos.

---

## 8. Clases

### Declaración

```gbn
class NombreClase
    var campo: tipo = NULL

    func init(self, param: tipo) -> NULL
        $self.campo = $param
    end

end
```

`self` hace referencia a la instancia actual y se pasa automáticamente como primer argumento cuando se llama a un método. No necesitas pasarlo al instanciar:

```gbn
var p: any = $Player("Juan")
$print($p.name)
$print($p.hp)
```

### Métodos

Los métodos se definen dentro de la clase igual que funciones, recibiendo `self` como primer parámetro:

```gbn
class Player
    var hp: int = NULL

    func init(self) -> NULL
        $self.hp = 100
    end

    func damage(self, amount: int) -> NULL
        $self.hp -= $amount
    end

end

var p: Player = $Player()
$p.damage(30)
$print($p.hp)  -- 70
```

### Acceso a campos

Se accede con punto (`.`) sin `$`:

```gbn
$print($p.name)
$p.hp = 50
```

---

## 9. Herencia

Una clase puede extender otra con `extends`:

```gbn
class Entity
    var hp: int = NULL

    func init(self) -> NULL
        $self.hp = 100
    end

end

class Enemy extends Entity
    var damage: int = NULL

    func __init__(self) -> NULL
        $self.hp = 50
        $self.damage = 10
    end

end

var e: Enemy = $Enemy()
$print($e.hp)     -- 50
$print($e.damage) -- 10
```

> ! Si la clase padre ya tiene un método `init()`, la clase hija debe usar `__init__()` en su lugar para evitar conflicto de nombres. La clase hija hereda todos los campos y métodos de la clase padre.

---

## 10. Enums

Los enums agrupan constantes con nombre bajo un tipo común:

```gbn
enum Direction = {UP, DOWN, LEFT, RIGHT}

var dir: int = Direction.UP
$print($dir)  -- 0
```

Los valores se asignan automáticamente a partir de `0`. Se accede a ellos con `NombreEnum.MIEMBRO`.

### `.null`, iteración, y `in`

Todo enum tiene un miembro implícito `.null` — un centinela que significa "aún no se ha guardado nada de esta enumeración". Es independiente de los miembros propios del enum y nunca se cuenta como uno de ellos:

```gbn
enum Direction = {UP, DOWN, LEFT, RIGHT}

var actual: Direction = Direction.null
$print($actual)  -- distinto al valor de cualquier miembro declarado
```

Un enum es directamente iterable con `for ... in`, y soporta el operador de membresía `in` — ambos recorren solo los miembros declarados, nunca `.null`:

```gbn
for d in $Direction
    $print(d)          -- UP, DOWN, LEFT, RIGHT — nunca .null
end

if Direction.UP in $Direction
    $print("UP es un miembro")
end
```

### Enums en clases

```gbn
enum ItemType = {WEAPON, ARMOR, CONSUMABLE}

class Item
    var name: str[32] = NULL
    var type: any = NULL

    func init(self, name: str[32], type: ItemType) -> NULL
        $self.name = $name
        $self.type = $type
    end

end

var espada: Item = $Item("Sword", $ItemType.WEAPON)
```


### Enums declarados dentro de una clase

Un enum también puede vivir dentro de la clase a la que pertenece. Los métodos lo usan por su nombre directo, una instancia lo expone como miembro (`$obj.Estado`, `$self.Estado`) y — como un enum es una constante — la propia clase también (`$Puerta.Estado`), sin necesidad de una instancia:

```gbn
class Puerta
    enum Estado = {CERRADA, ABIERTA, BLOQUEADA}
    var estado: int = 0

    func init() -> NULL
        $self.estado = $Estado.CERRADA
    end

    func bloquear() -> NULL
        var destino: Estado = $Estado.BLOQUEADA   -- también válido como anotación de tipo
        $self.estado = $destino
    end
end

var p: Puerta = $Puerta()
$p.bloquear()
$print($p.estado == $Puerta.Estado.BLOQUEADA)   -- true
$print($p.Estado.ABIERTA)                       -- 1
```

Las clases hijas heredan los enums de su padre (`$Hija.Estado`). Los campos y métodos, a diferencia de los enums, solo se alcanzan mediante una instancia. Si la clase viene de otro archivo, sus enums y eventos siguen funcionando con `@from ... @use $$Clase`.

---

## 11. Arrays

### Declaración

```gbn
var numbers: array[int] = []
```

Usa `[]` para inicializar un array vacío. Usar `NULL` sin asignar elementos inmediatamente causará un error al intentar añadir.

### Métodos de array

| Método | Descripción |
|--------|-------------|
| `.append(valor)` | Añade un elemento al final |
| `.remove(indice)` | Elimina el elemento en la posición dada |
| `.size()` | Retorna el número de elementos |
| `.duplicate()` | Retorna una copia del array |
| `.push_back(valor)` | Alias de `append` |

```gbn
$numbers.append(10)
$numbers.append(20)
$numbers.append(30)

$print($numbers)       -- [10, 20, 30]

$numbers[1] = 50
$print($numbers)       -- [10, 50, 30]
```

### Arrays con tamaño máximo

```gbn
var lista: array[int][10] = []
```

Esto limita el array a un máximo de 10 elementos.

### Arrays de objetos

```gbn
var enemies: array[any] = []
$enemies.append($Enemy(10))
$print($enemies[2].hp)
```

---

## 12. Diccionarios

### Declaración

```gbn
var inventory: dict[int] = {}
```

### Uso básico

```gbn
$inventory["Potion"] = 5
$inventory["Sword"] = 1
$print($inventory)  -- {"Potion": 5, "Sword": 1}
```

### Diccionarios de objetos

```gbn
var inventory: dict[any] = {}
$inventory["weapon"] = Item("Sword")
$print($inventory["weapon"].name)
```

### Métodos de diccionario

| Método | Descripción |
|--------|-------------|
| `.size()` | Retorna el número de entradas |
| `.remove(clave)` | Elimina la entrada con esa clave |
| `.clear()` | Elimina todas las entradas, en el mismo lugar (otras variables que referencian el mismo diccionario ven el cambio) |
| `.duplicate()` | Retorna una copia del diccionario |

---

## 13. Estructuras de control

### Condicional `if / elseif / else`

```gbn
if $x > 10
    $print("mayor")
elseif $x == 10
    $print("igual")
else
    $print("menor")
end
```

`elif` también se acepta como forma corta de `elseif`.

### Bucle `while`

```gbn
var i: int = 0
while $i < 10
    $print($i)
    $i += 1
end
```

### Bucle `for in`

Itera sobre arrays, rangos o diccionarios:

```gbn
for item in $enemies
    $print($item.hp)
end

for n in $range(5)
    $print($n)
end
```

### Condicional `match`

Compara un sujeto contra varios valores posibles. Cada caso se abre con `case valor1, valor2` (se permiten varias etiquetas separadas por coma). Solo se ejecuta el primer caso que coincide (o `else`, si está presente); no hay fallthrough entre casos.

```gbn
match $dia
    case 1
        $print("Lunes")
    case 2, 3
        $print("Martes o miércoles")
    else
        $print("Otro día")
end
```

Las etiquetas de caso pueden ser cualquier expresión evaluable: literales, variables, miembros de enum (`Color.RED`), incluso literales de array/dict (`[1, 2, 3]`, `{"a": 1}`). Si nada coincide y no hay `else`, no pasa nada — no se lanza error.

### Palabras clave de control de bucles

| Keyword | Comportamiento |
|---------|----------------|
| `break` | Sale del bucle actual |
| `continue` | Salta a la siguiente iteración |
| `loop` | Reinicia la iteración actual desde el principio |
| `pass` | No hace nada (marcador de bloque vacío) |

`loop` es fácil de confundir con `continue` porque en un `while` simple se ven parecidos, pero no son lo mismo: `continue` avanza a la *siguiente* iteración (el siguiente ítem de un `for`, o vuelve a revisar la condición de un `while`), mientras que `loop` vuelve a ejecutar la *misma* iteración desde el principio, con su estado exactamente como estaba — el mismo ítem del `for`, sin revisar de nuevo la condición del `while` — hasta que termina normalmente.

```gbn
var intentos: int = 0
for item in [10, 20]
    $intentos += 1
    $print(f"probando {item}")
    if item == 10 and $intentos < 2
        loop  -- reinicia con item todavía en 10, no 20
    end
end
-- imprime: probando 10 / probando 10 / probando 20
```

### `await`

Espera hasta que una condición sea verdadera, con polling cada 10 ms. La condición puede ser cualquier expresión, o un [evento](#eventos-como-condiciones) (verdadero una vez emitido). **Quien ejecuta el `await` es quien espera**, y el resto del programa no se congela:

- en **código asíncrono** (una función o bloque [`#async`](#async)) solo espera ese hilo;
- en cualquier otro sitio detiene el *flujo síncrono* — el programa principal — exactamente como siempre, pero mientras espera los hilos asíncronos siguen corriendo (así esperar algo que una función asíncrona está a punto de asignar nunca produce un bloqueo mutuo).

```gbn
var listo: bool = false

#async func esperar_y_saludar(nombre: str) -> NULL
    $print("esperando...")
    await $listo               -- solo espera este hilo
    $print("hola " + $nombre)
end

func init() -> NULL
    $esperar_y_saludar("Ana")  -- vuelve al instante; el hilo nuevo recibe su turno un momento después
    $print("main sigue")      -- así que esto se imprime primero, luego "esperando..."
    $_create_timer(0.1)
    $listo = true              -- en pocos milisegundos: "hola Ana"
end
```

### `#async`

`#async` hace que el código se ejecute **a la vez** que el resto del programa, en hilos propios, sin bloquear nada. Tiene tres formas:

```gbn
-- 1. una función: cada llamada inicia un hilo y devuelve NULL al instante
#async func contador(etiqueta: str) -> NULL
    for i in range(0, 3)
        $print($etiqueta, $i)
        $_create_timer(0.1)
    end
end

-- 2. una llamada o cualquier sentencia suelta
#async $contador("b")
#async $input("Esto no detendrá el flujo... ")
#async $total = $calculo_pesado()

-- 3. un bloque entero: while, for, if, match o try
#async while $activo
    $consultar_algo()
end
```

- **A la vez.** Los hilos se turnan cada un par de milisegundos, siempre *entre dos sentencias*, de modo que un bucle en un hilo ya no detiene a otro y un `while true` puede correr junto al programa principal. Todo lo que espera — `$_create_timer`, una petición de red, `$input`, una llamada a C compilado — cede su turno mientras espera, así que esperar no le cuesta nada a los demás. Solo un hilo ejecuta GybinScript a la vez: los datos internos del intérprete nunca los tocan dos a la vez, pero **las variables que compartas son cosa tuya**: dos hilos haciendo `$n += 1` aún pueden perder una actualización.
- **Resultados.** Una llamada asíncrona evalúa a `NULL`, y el valor de retorno de la función se descarta al terminar. Devuelve resultados mediante una variable, un evento o un parámetro, y usa [`await`](#await) para esperarlos.
- **Vida del programa.** Cuando termina el flujo principal el programa sigue vivo hasta que acabe el código asíncrono (un hilo que nunca termina lo mantiene corriendo, como cualquier hilo de fondo). `$exit()` lo termina todo de golpe, desde cualquier hilo.
- **Errores.** Un error que nada captura dentro de una función o bloque asíncrono se imprime, los demás hilos continúan y el programa termina con estado 1.
- **Métodos y eventos.** `#async func` funciona dentro de clases; un handler `#async` conectado a un evento corre en su propio hilo cada vez que se emite, así que `emit` no lo espera.
- **`#async` sobre cualquier otra cosa no hace nada.** En una variable, constante, enum, evento o clase la etiqueta se acepta y se ignora: los valores pueden cambiar en cualquier momento de todos modos, no hay nada que volver asíncrono.
- Una función nativa propia que espere algo externo puede ceder su turno poniendo `mi_funcion.gbn_blocking = True` (módulos Python importados con `@use`/`@from`).

## 14. Manejo de errores

```gbn
try
    -- código que puede fallar
catch
    -- código que se ejecuta si hay un error
end
```

También se acepta `except` como alias de `catch`:

```gbn
try
    var x: int = $int("no_es_numero")
except
    $print("Ocurrió un error de conversión")
end
```

Sin ningún tipo, `catch`/`except` maneja todos los errores. Un cuerpo de `catch`/`except` vacío es válido: silencia el error y no hace nada más.

### Atrapar tipos de error específicos

Escribe uno o más tipos de error después de `catch`/`except` para manejar solo esos. Cada tipo se escribe como un puntero (`$$Tipo`) y varios se separan con comas. Cualquier otro error sigue propagándose con normalidad:

```gbn
try
    var y: any = $no_declarada
except $$NameError
    $print("variable no declarada")
end

try
    -- código que puede fallar
except $$SyntaxError, $$ValueError
    $print("problema de sintaxis o de valor")
end
```

Atrapar un tipo general también atrapa los más específicos que agrupa: `$$LookupError` maneja tanto `IndexError` como `KeyError`, por ejemplo.

### Guardar el error (`-> nombre`)

Agrega `-> nombre` al final de la cabecera para guardar el error en una variable. Contiene un string con el tipo de error, dónde ocurrió y el mensaje:

```gbn
try
    var y: any = $no_declarada
catch -> e
    $print($e)   -- NameError: juego.gbn:3:3: Variable not declared: no_declarada
end
```

Se combina con los tipos:

```gbn
except $$ValueError, $$TypeError -> e
```

### Tipos de error

Todo error muestra su tipo al inicio del mensaje en lugar de un `Error:` genérico:

```
NameError: juego.gbn:12:3: Variable not declared: x
```

| Tipo | Se produce cuando |
|------|-------------------|
| `NameError` | Una variable, función o clase no está declarada |
| `TypeError` | Un valor tiene el tipo incorrecto o una operación no es válida para él |
| `ValueError` | Un valor no es aceptable |
| `SyntaxError` | El código está mal formado (por ejemplo, un bloque sin `end`) |
| `IndexError` | Un índice de array está fuera de rango |
| `KeyError` | Una clave de diccionario no existe |
| `LookupError` | Agrupa `IndexError` y `KeyError` |
| `GybinError` | Agrupa los tres errores propios del lenguaje de abajo |
| `EventError` | Un [evento](#16-eventos) se usa incorrectamente — por ejemplo, conectar algo que no es una referencia a función. También lo maneja `$$TypeError` |
| `PointerError` | Un [puntero](#15-punteros) se usa incorrectamente, o no coincide con su anotación `ptr[...]`. También lo maneja `$$TypeError` |
| `BitWidthError` | Un valor no cabe en un `int[N]`/`float[N]`, o una coerción mezcla anchos distintos (ver [§3](#3-tipos-de-datos)). También lo maneja `$$ValueError` |

```gbn
try
    var pequeno: int[8] = 500
except $$BitWidthError -> e
    $print($e)
end

try
    $player_is_dead.connect(5)
except $$GybinError -> e
    $print("problema con evento, puntero o ancho de bits: " + $e)
end
```

---

## 15. Punteros

El operador `$$` crea un puntero a una variable, constante, función, clase o evento existente (ej. `$$hp`, `$$Damage`, `$$self.hp`, `$$arr[0]`, `$$player_is_dead`). Se tipa con `ptr` — la única anotación que puede contener un valor puntero:

```gbn
var hp: int = 100
var ref: ptr = $$hp
```

> ! Leer una variable puntero directamente (`$print(ref)`) imprime el puntero mismo, no el valor al que refiere — usa `.value` o `.get()` para leer a través de él.

### Métodos y propiedades del puntero

Un puntero nunca lleva una copia de lo que apunta — resuelve el objetivo de nuevo cada vez que se usa alguno de estos:

| Miembro | Descripción |
|---------|-------------|
| `.value` | Obtiene el valor actual de la variable/constante referenciada. También se puede asignar (`$ref.value = 75`) para escribir a través del puntero |
| `.get()` | Igual que `.value`, como llamada a método |
| `.set(valor)` | Igual que asignar `.value`, como llamada a método |
| `.call(args...)` | Invoca la función/clase referenciada, reenviando los argumentos dados |
| `.name` | El nombre del espacio de memoria referenciado |
| `.is_callable` | `true` si el puntero refiere a una función o clase, `false` para una variable/constante |
| `.is_mutable` | `true` solo para una variable no-`#reserved` y no-constante |
| `.size` | Tamaño aproximado en bytes del valor referenciado |
| `.ref` | La dirección de memoria real (identidad) del valor referenciado |

```gbn
var hp: int = 100
var ref: ptr = $$hp

$print(ref.value)   -- 100
$ref.value = 75
$print(hp)           -- 75

func saludar(nombre: str) -> NULL
    $print("Hola " + nombre)
end

var fp: ptr = $$saludar
$fp.call("Carlos")   -- Hola Carlos
```

### Reglas

- Solo las variables pueden cambiarse a través de un puntero. Las constantes siempre son inmutables, y las funciones/clases no pueden recibir un valor asignado - `.set()`/`.value = ...` lanza un error en cualquiera de los dos casos.
- Una variable declarada con `#reserved` nunca puede mutarse a través de un puntero, ni siquiera por código que tenga una referencia a ella.
- Escribir a través de un puntero (`.set()`/`.value = ...`) acepta cualquier tipo de valor; una discrepancia contra el tipo declarado del objetivo produce una advertencia (con `--w`) en lugar de un error de tipo estricto.
- Referenciar una función o clase por su nombre a secas (sin `$$`) es un error de script — `$$nombre` es la única forma de obtener una referencia a una sin invocarla.

Un puntero a un método (`$$self.metodo`, `$$objeto.metodo`) cuenta como función: se puede invocar con `.call(...)`, tiene `.is_callable == true`, cumple `ptr[func]` y se puede conectar a un [evento](#16-eventos).

Los punteros permiten acceso indirecto y pueden apuntar a rutas complejas (`$$objeto.campo`, `$$array[0]`). Son útiles para alias, referencias dinámicas, y para pasar referencias a funciones (por ejemplo, al conectar handlers a un [evento](#16-eventos)).

### Punteros tipados: `ptr[destino][datos]`

Un `ptr` simple acepta un puntero a cualquier cosa. Dos corchetes opcionales lo acotan:

- **Primer corchete — a qué puede apuntar:** `var`, `const`, `event`, `func`, `class` (separa varios con comas).
- **Segundo corchete — el tipo de dato que debe contener:** `int`, `str`, el nombre de una clase, etc. (separa varios con comas).

Un corchete vacío, o con `any` dentro, significa que esa parte no tiene restricción.

```gbn
var p1: ptr[func] = $$saludar                -- solo funciones
var p2: ptr[var,const][int,float] = $$hp      -- una variable o constante que contenga un int o un float
var p3: ptr[var][Fighter] = $$heroe           -- una variable que contenga una instancia de Fighter
var p4: ptr[event] = $$player_is_dead         -- solo eventos
var p5: ptr[] = $$hp                           -- igual que un ptr simple
var p6: ptr[any][any] = $$hp                   -- igual que un ptr simple
```

Para las clases, el segundo corchete indica qué clase (o clases) acepta: la clase nombrada o cualquier clase que la extienda.

```gbn
class Fighter
    var hp: int = 10
end

class Warrior extends Fighter
    var armor: int = 5
end

class Enemy
    var atk: int = 5
end

var a: ptr[class][Fighter] = $$Warrior          -- OK: Warrior extiende Fighter
var b: ptr[class][Fighter,Enemy] = $$Enemy      -- OK
var c: ptr[class][Fighter] = $$Enemy            -- PointerError
```

Un puntero que no coincide con su anotación produce un `PointerError` (ver [§14](#14-manejo-de-errores)).

### Punteros a dirección cruda

Un `ptr` también puede construirse a partir de una dirección entera cruda en lugar de `$$objetivo`:

```gbn
var memoria: ptr = 0x7fff5fbff80c
```

> ! Esto **no** desreferencia memoria real del proceso — hacer eso de forma segura desde un intérprete que recorre el árbol de sintaxis no es posible (no hay forma de saber si una dirección dada siquiera es válida, e intentarlo de todas formas arriesga tumbar el proceso o leer memoria que no es tuya). Lo que se obtiene en cambio es un handle opaco que lleva la dirección como pura identidad:

```gbn
$print($memoria.ref)          -- la dirección misma
$print($memoria.name)         -- "0x7fff5fbff80c"
$print($memoria.is_callable)  -- false
$print($memoria.is_mutable)   -- false
$print($memoria.size)         -- tamaño nativo de puntero (8 bytes)

$print($memoria.value)        -- error: no hay nada que desreferenciar
$memoria.value = 5             -- error: no hay nada donde escribir
$memoria.call()                -- error: no hay nada que llamar
```

Mismo objeto, misma superficie de miembros que un puntero normal — `.value`, `.set()` y `.call()` simplemente no tienen nada sobre qué actuar, y lo dicen claramente en vez de adivinar.

---

## 16. Eventos

Un `event` declara una señal ligera: un nombre más una lista de parámetros:

```gbn
event player_is_dead(entity: str)
```

Las anotaciones de tipo en los parámetros son solo documentación - un evento no tiene cuerpo propio contra el cual validarlas.

### Métodos

Todo evento expone lo siguiente, todo se usa con el prefijo `$` como cualquier otra llamada:

| Miembro | Descripción |
|---------|-------------|
| `.connect(handler)` | Registra una función para que se ejecute cada vez que el evento se dispare. `handler` debe ser un puntero a una función creado con `$$nombre_funcion`; el nombre a secas, o un puntero a cualquier otra cosa (una variable, clase, evento...), produce un `EventError` |
| `.disconnect(handler)` | Quita ese handler del evento. No hace nada si no estaba conectado |
| `.reconnect(handler)` | Desconecta y vuelve a conectar el handler, de modo que queda conectado exactamente una vez — útil para evitar que se ejecute dos veces en cada `.emit()` |
| `.emit(args...)` | Llama a cada handler conectado, en el orden en que se conectaron, reenviando los argumentos dados. La cantidad de argumentos debe coincidir con la cantidad de parámetros que declara el evento |
| `.last_connection` | Propiedad (sin paréntesis): un puntero al handler conectado más recientemente, o `NULL` si no hay ninguno conectado |

```gbn
event player_is_dead(entity: str)

func on_player_dead(entity: str) -> NULL
    $print(entity + " murió")
end

$player_is_dead.connect($$on_player_dead)

if $vida <= 0
    $player_is_dead.emit("Zombie")
end
```

Se pueden conectar varios handlers al mismo evento; todos se ejecutan, en el orden en que fueron conectados, al hacer `.emit(...)`.

`.disconnect(...)` acepta cualquier puntero a la misma función, así que no necesitas guardar el que usaste para conectar:

```gbn
$player_is_dead.disconnect($$on_player_dead)
```

```gbn
$player_is_dead.connect($$on_player_dead)
$player_is_dead.connect($$on_player_dead)     -- conectado dos veces: se ejecuta dos veces por emit
$player_is_dead.reconnect($$on_player_dead)   -- ahora está conectado exactamente una vez

$print($player_is_dead.last_connection.name)  -- on_player_dead
```

### Modificadores en enums y eventos

Un enum o un evento acepta las mismas etiquetas que las demás declaraciones, solas o combinadas, en cualquier orden:

| Etiqueta | En un enum o evento |
|----------|---------------------|
| `#reserved` | Privado. A nivel de script no se puede importar (`@use` lo oculta, `@from … @use $$Nombre` se rechaza). Dentro de una clase es de la clase: sus métodos lo usan (`$Nombre`, `$self.Nombre`, y `$Clase.Nombre` para un enum) y nadie más, ni siquiera en el mismo archivo; las clases hijas sí |
| `#public` | El valor por defecto: visible como siempre |
| `#onready` | Se define antes de que corra el resto del código, así que se puede usar encima de la línea que lo declara — a nivel de script y dentro de una clase (el cuerpo de la clase se procesa antes de `init`) |
| `#mutable`, `#inmutable` | Se aceptan y se ignoran: un enum ya es constante y un evento no tiene valor que proteger |
| `#async` | Se acepta y se ignora |

```gbn
#reserved enum Interno = {A, B}           -- solo este archivo
#onready event iniciado(por: str)          -- usable antes de esta línea

class Boveda
    #reserved enum Cerrojo = {ABIERTO, CERRADO}   -- solo los métodos de Boveda (y sus hijas)
    #reserved event forzada(por: str)
    enum Nivel = {BAJO, ALTO}                      -- público: $boveda.Nivel, $Boveda.Nivel
end
```

### Eventos declarados dentro de una clase

El cuerpo de una clase puede declarar eventos. Cada **instancia** tiene los suyos, con sus propios handlers, y es un miembro de la instancia: un método lo nombra directamente o mediante `$self`, y desde fuera se alcanza a través del objeto.

```gbn
class Puerta
    event abierta(por: str)

    func abrir(quien: str) -> NULL
        $abierta.emit($quien)                -- nombre directo, o $self.abierta.emit(...)
    end

    func vigilar() -> NULL
        $self.abierta.connect($$self.anotar) -- un puntero a su propio método funciona
    end

    func anotar(por: str) -> NULL
        $print("abierta por " + $por)
    end
end

func al_abrir(por: str) -> NULL
    $print("alguien: " + $por)
end

var a: Puerta = $Puerta()
var b: Puerta = $Puerta()
$a.abierta.connect($$al_abrir)
$a.abrir("Ana")     -- alguien: Ana
$b.abrir("Beto")    -- nada: b tiene su propio evento abierta
```

Un evento no se puede leer desde la clase misma (`$Puerta.abierta` es un error): hay uno por instancia. Las clases hijas heredan los eventos de su padre.

### Eventos como condiciones

Un evento se puede usar directamente como condición: es `false` hasta la primera vez que se emite y `true` a partir de entonces.

```gbn
event level_loaded(name: str)

func init() -> NULL
    if $level_loaded
        $print("todavía no se imprime")
    end

    $level_loaded.emit("Bosque")

    if $level_loaded
        $print("se imprime: el evento ya fue emitido")
    end
end
```

---

## 17. Módulos e importaciones

### `@use` — importar un módulo

Carga un archivo `.gbn` (u otro soportado) y expone todos sus símbolos en el ámbito actual:

```gbn
@use "utils.gbn"
@use "helpers"        -- detecta la extensión automáticamente
```

La importación es idempotente: si un módulo ya fue cargado, no se vuelve a ejecutar.

### Importar varios módulos a la vez

```gbn
@use math, random, sys
```

Cada uno se carga de forma independiente, exactamente como si tuviera su propia línea `@use`. No se permite `@as` en un `@use` con varios módulos — un solo alias no puede representar varios módulos distintos — impórtalos uno por línea si cada uno necesita su propio nombre:

```gbn
@use math @as mate
@use random @as rand
```

### `@from` / `@as` — importar con alias

Carga un módulo y lo expone como un namespace con nombre:

```gbn
@from "utils.gbn" @as utils
$print($utils.mi_funcion())
```

`@use ruta @as alias` (un solo módulo) hace exactamente lo mismo — es la misma funcionalidad, alcanzada desde cualquiera de las dos palabras clave.

### Importaciones selectivas (`@from ... @use`)

Cargar un módulo entero solo para usar una o dos de sus funciones desperdicia memoria en todo lo demás que define, y puede llenar la salida de `--w` con advertencias sobre símbolos que quien importa nunca pidió. `@from modulo @use $$simbolo` carga únicamente los símbolos nombrados en lugar de ejecutar el módulo completo y traer todo lo que expone:

```gbn
@from math @use $$_sqrt
$print($_sqrt(4.0))
```

Varios símbolos del mismo módulo, separados por coma:

```gbn
@from math @use $$_PI, $$_E, $$_sqrt
```

Agrega `@as` para agrupar los símbolos seleccionados bajo un solo namespace en lugar de que caigan directo en el ámbito actual — permitido aquí (a diferencia del caso de `@use` con varios módulos de arriba) porque todo sigue viniendo de un solo módulo:

```gbn
@from sys @use $$_format_time, $$_miliseconds @as os
$print($os._format_time())
```

Los símbolos `#reserved` siguen sin poder importarse así, ni selectivamente ni de otra forma.

### Formatos soportados

| Extensión | Comportamiento |
|-----------|----------------|
| `.gbn` | Se ejecuta e integra al ámbito actual |
| `.py` | Se carga como módulo Python; sus atributos públicos se exponen |
| `.c`, `.cpp` | Invocable: se compila en la primera llamada — ver [Llamar a código C, C++ y shell](#llamar-a-código-c-c-y-shell) — y, como antes, el texto queda en un diccionario bajo `__source__` |
| `.sh`, `.bash` | Invocable: cada función del script se ejecuta en un subproceso — misma sección |
| `.asm`, `.h` | El código fuente se expone como diccionario bajo `__source__` |

### Llamar a código C, C++ y shell

```gbn
@use mathlib.c                       -- enlaza las funciones que uses:  $add(2, 3)
@from shapes.cpp @as shapes          -- un espacio de nombres:          $shapes.area(6, 7)
@from tools.sh @use $$saludar        -- nombres elegidos:               $saludar("Ana")
```

Importar no compila ni ejecuta nada: C y C++ se compilan (con `gcc`/`g++`, `cc`, `clang`, o `$CC`/`$CXX`) la primera vez que se llama a una función del archivo, y se guardan en caché, así que un archivo importado solo por su texto (`$mathlib["__source__"]`) funciona sin compilador. Todas las formas dan además el diccionario `__source__`, `__path__`, `__lang__`, `__functions__` (lo que se puede llamar) y `__skipped__` (lo que se dejó fuera, y por qué).

**C y C++.** La firma de cada definición de función de nivel superior se lee del código:

| Tipo C | GybinScript |
|--------|-------------|
| `int`, `long`, `unsigned …`, `size_t`, `intN_t` … | `int` |
| `float`, `double` | `float` |
| `bool` / `_Bool` | `bool` |
| `char *`, `const char *` | `str` (UTF-8); `NULL` ↔ `NULL` |
| `T *` / `T[]` de un tipo numérico | `array` — la función C puede escribir en él y el array se actualiza en el sitio |
| retorno `void` | `NULL` |

Una función C se puede llamar las veces que quieras y conserva su estado `static`. Las constantes `#define NOMBRE 3`, `3.14` o `"texto"` aparecen como valores (`$mathlib["NOMBRE"]`). En C++ cada función recibe un gemelo `extern "C"`, así que el nombre decorado es irrelevante. Se dejan fuera (y se listan en `__skipped__`): funciones `static`, nombres sobrecargados, plantillas, miembros, todo lo que esté dentro de un namespace, y structs, referencias, `void *`, punteros a punteros, punteros a función o parámetros variádicos. Los argumentos por defecto hay que pasarlos explícitamente. Un archivo con el mismo nombre que una de sus funciones (`add.c` con `add()`) se alcanza como `$add.add(…)` o con `@from add.c @use $$add`.

**Shell.** Cada `nombre() { … }` / `function nombre { … }` es una función; los argumentos se pasan como cadenas y devuelve lo que imprimió (sin el salto de línea final). Un estado de salida distinto de cero lanza un error; lo que escriba por stderr se muestra. El intérprete es el de la línea `#!` del script y, si no hay, `bash` para `.bash` y `sh` para `.sh`. El archivo se carga (`source`) en cada llamada, así que los comandos de nivel superior se ejecutan cada vez: conviene que un script al que se llama contenga solo definiciones de funciones.

Una función C compilada, o una función de shell, no detiene a otros hilos [`#async`](#async) mientras corre. Un ejecutable compilado (`--c`) necesita el código fuente C/C++ y un compilador donde se ejecute.

### Búsqueda automática de módulos

Si el path no contiene `/` y no empieza con `.`, el intérprete también busca en la carpeta `libs/` del proyecto.

---

## 18. Gestión de memoria

El intérprete tiene un límite configurable de **1024 slots** de memoria por defecto.

### `free` — liberar un espacio en memoria

Elimina explícitamente una variable del ámbito:

```gbn
$free($$mi_dato) 
```

`free` acepta uno o varios punteros de cualquier tipo (variables, constantes, funciones, clases, eventos), separados por comas:

```gbn
$free($$primero, $$segundo, $$tercero)
```

### `expand_memory` — ampliar el límite

Aumenta el número máximo de slots disponibles:

```gbn
$expand_memory(512)
```

> ! Esto emite una advertencia en `stderr` indicando el cambio.

### `breakpoint` — pausar ejecución

Pausa la ejecución y devuelve un resumen de la memoria:

```gbn
$breakpoint()
```

### Caché de expresiones

Las expresiones que aparecen repetidamente (por ejemplo, dentro de un bucle) se almacenan en caché como AST la primera vez que se parsean, evitando reparseos innecesarios en cada ciclo:

```gbn
var i: int = 0
while $i < 10000
    var x = ($i * 5) + (20 / 2)  -- la expresión se cachea
    $i += 1
end
```

### Caché y `--nch`

Dos funcionalidades guardan resultados para ahorrar trabajo en usos repetidos:

- **`#onready func`** recuerda el resultado de una función para cada conjunto distinto de argumentos (ver [§7](#funciones-en-caché-onready-func)).
- **`$preload(ruta)`** lee un archivo una vez y recuerda su contenido (ver [§19](#19-funciones-nativas-built-ins)).

Ejecuta con `--nch` para desactivar ambas en esa ejecución: las funciones en caché siempre ejecutan su cuerpo, y `$preload` siempre lee del disco.

```bash
Gybin mi_script.gbn --nch
```

### Garbage collector post-ejecución

Al terminar la ejecución, el motor libera automáticamente símbolos globales que fueron definidos pero nunca leídos (variables globales, funciones, clases, namespaces importados). También puede usarse `$free($var)` si es necesario.

### `--sm` — resumen de memoria

Al usar la flag `--sm`, el intérprete imprime el estado completo de la memoria al terminar:

```
Total memory: hp:int=100 | name:str='Juan' | ...
```

---

## 19. Funciones nativas (built-ins)

Estas funciones están disponibles sin necesidad de importar nada:

| Función | Descripción |
|---------|-------------|
| `$print(valor)` | Imprime un valor |
| `$reprint(valor)` | Como `$print`, pero sobreescribe la línea actual en lugar de iniciar una nueva — ver abajo |
| `$int(valor)` | Convierte a entero |
| `$float(valor)` | Convierte a flotante |
| `$str(valor)` | Convierte a string |
| `$bool(valor)` | Convierte a booleano |
| `$range(n)` | Genera un rango de 0 a n-1 |
| `$len(coleccion)` | Retorna la longitud de una colección |
| `$file_read(ruta)` | Lee un archivo completo como string |
| `$file_lines(ruta)` | Lee un archivo como array de líneas |
| `$file_write(ruta, contenido)` | Escribe (sobreescribe) un archivo |
| `$file_append(ruta, contenido)` | Añade contenido al final de un archivo |
| `$file_exists(ruta)` | Retorna `true` si el archivo existe |
| `$preload(ruta)` | Lee un archivo como `$file_read`, pero recuerda su contenido — ver abajo |
| `$eval()` | Ejecuta expresiones como cadenas de texto |
| `$exit()` | Termina el programa en el momento |

### Argumentos con nombre de `$print`

`$print` acepta `sep`, `end` y `flush` por nombre:

```gbn
$print("a", "b", sep="-", end="")   -- a-b, sin salto de línea final
$print("c")
```

### `$preload` — leer un archivo una sola vez

`$preload(ruta)` devuelve el contenido completo de un archivo como string, igual que `$file_read(ruta)`. La diferencia es que recuerda el resultado para esa ruta: las llamadas posteriores con la misma ruta devuelven el contenido guardado al instante, sin volver a tocar el disco, aunque el archivo haya cambiado mientras tanto.

```gbn
var config: str = $preload("config.txt")   -- lee el archivo
var otra_vez: str = $preload("config.txt") -- devuelve el contenido guardado
```

Ejecuta con `--nch` para que cada `$preload` lea del disco.

### `$reprint` — actualizar una línea en el mismo lugar

La salida de estado/progreso normalmente necesita sobreescribir la misma línea de terminal en vez de desplazar una nueva en cada llamada. `$reprint` hace eso sin tener que escribir `\r` y una secuencia ANSI de limpieza a mano:

```gbn
$reprint("cargando 10%")
$reprint("cargando 100%")
$reprint("listo!", end="\n")   -- pasa end="\n" para cerrar la línea y volver a un $print normal
$print("después")
```

Por defecto no agrega salto de línea (así la siguiente llamada sigue sobreescribiendo) y hace flush inmediatamente. Con `end="\n"` se comporta exactamente como `$print`, así que no se pierde nada por usarlo en general.

---

## 20. Biblioteca estándar (stdutils)

`stdutils.gbn` se carga automáticamente al inicio de cada programa (con `--nstdu` se omite: solo quedan disponibles las funciones nativas, y un script que use `vec2`, `$is_array`, `$input`, etc. falla con *Variable not declared*). Proporciona:

### Constante de versión

```gbn
$print($GBN.VERSION) 
```

### Funciones de colecciones

| Función | Descripción |
|---------|-------------|
| `$contains(coleccion, elemento)` | `true` si el elemento está en la colección |
| `$index_of(coleccion, elemento)` | Índice del elemento, o `-1` si no existe |
| `$has_key(dict, clave)` | `true` si la clave existe en el diccionario |
| `$merge_dict(dest, origen)` | Fusiona `origen` en `dest` y retorna el resultado |
| `$flatten(colecciones)` | Fusiona una o varias colecciones en una sola |
| `$unique(coleccion)` | Elimina elementos duplicados |
| `$reverse(coleccion)` | Devuelve los elementos de una colección con orden inverso |

### Funciones de cadenas

| Función | Descripción |
|---------|-------------|
| `$str_split(texto, delimitador)` | Divide una cadena en un array |
| `$str_join(separador, items)` | Une un array de strings en uno solo |
| `$to_lower(texto)` | Convierte a minúsculas |
| `$to_upper(texto)` | Convierte a mayúsculas |
| `$starts_with(texto, prefijo)` | `true` si el texto empieza con el prefijo |
| `$ends_with(texto, sufijo)` | `true` si el texto termina con el sufijo |
| `$repeat(texto, rango)` | Repite `n` veces una cadena |
| `$trim(texto)` | Elimina los espacios de una cadena |
| `$replace(texto, viejo, nuevo)` | Reemplaza los textos de una cadena por otra |

### Clases vectoriales

| Función | Descripción |
|---------|-------------|
| `$vec2(x, y)` | Vector de 2 valores flotantes |
| `$vec2i(x, y)` | Vector de 2 valores enteros |
| `$vec3(x, y, z)` | Vector de 3 valores flotantes |
| `$vec3i(x, y, z)` | Vector de 3 valores enteros |
| `$color(r, g, b, a)` | Vector de 4 valores flotantes, con valor minimo de 0 y máximo de 1, siendo `a` 1 por defecto si no se asigna ningún valor |

> Puedes acceder en cualquier momento a los valores de los vectores `.x, .y, .z` o `.r, .g, .b, .a`
> Todos los vectores poseen la función `.zero()`

El vector `$color()` posee un argumento con nombre `$preset=`, opcional para colores por nombre en una enumeración, en lugar de con argumentos para todos los canales RGBA

| Color | Equivalencia |
|-------|--------------|
| `$Color.YELLOW` | `$color(1.0, 1.0, 0.0, 1.0)` |
| `$Color.BLUE` | `$color(0.0, 0.0, 1.0, 1.0)` |
| `$Color.RED` | `$color(1.0, 0.0, 0.0, 1.0)` |
| `$Color.GREEN` | `$color(0.0, 1.0, 0.0, 1.0)` |
| `$Color.VIOLET` | `$color(0.93333334, 0.50980395, 0.93333334, 1.0)` |
| `$Color.PURPLE` | `$color(0.627451, 0.1254902, 0.9411765, 1.0)` |
| `$Color.MAGENTA` | `$color(1.0, 0.0, 1.0, 1.0)` |
| `$Color.PINk` | `$color(1.0, 0.7529412, 0.79607844, 1.0)` |
| `$Color.SKYBLUE` | `$color(0.5294118, 0.80784315, 0.92156863, 1.0)` |
| `$Color.BLACK` | `$color(0.0, 0.0, 0.0, 1.0)` |
| `$Color.WHITE` | `$color(1.0, 1.0, 1.0, 1.0)` |
| `$Color.GRAY` | `$color(0.74509805, 0.74509805, 0.74509805, 1.0)` |
| `$Color.ORANGE` | `$color(1.0, 0.64705884, 0.0, 1.0)` |
| `$Color.LIME` | `$color(0.0, 1.0, 0.0, 1.0)` |

### Datos

| Función | Descripción |
|---------|-------------|
| `$is_array(valor)` | `true` si es una colección |
| `$is_dict(valor)` | `true` si es un diccionario |
| `$is_ptr(valor)` | `true` si es un puntero |
| `$type(valor)` | Devuelve la clase del tipo de dato en el argumento |
| `$type_of(valor)` | Como `$type` pero devuelve el valor de una enumeración para facilitar comparaciones |

La enumeración `Type` contiene diferentes tipos de dato como valor usado para la función `$type_of` para hacer comparaciones:

| Tipo | Equivalencia |
|------|--------------|
| `$Type.STRING` | 0 |
| `$Type.INT` | 1 |
| `$Type.FLOAT` | 2 |
| `$Type.BOOL` | 3 |
| `$Type.POINTER` | 4 |
| `$Type.OBJECT` | 5 |
| `$Type.null` | -1 (Por defecto en cualquier enumeración) |

### Delimitación de cantidades

El primer argumento de `$max()` o `$min()` son los valores a limitar, el segundo es la limitante. Si el valor a limitar sobrepasa la limitante se devuelve automáticamente el valor de la limitante

```gbn
var valor_min: int = $min(25, 12) -- El valor mínimo posible es 12
var valor_max: int = $max(72, 100) -- El valor máximo posible es 100
```

### Entrada del usuario

```gbn
var nombre: str[64] = $input("¿Cómo te llamas? ")
```

Con `$auto_intro=true` la primera tecla pulsada termina la entrada — sin Enter — y se devuelve ese único carácter (Enter solo devuelve `""`). Sin terminal (una tubería, un archivo) lee un carácter del flujo:

```gbn
var respuesta: str = $input("¿Continuar? (s/n): ", $auto_intro=true)
```

`$input` espera al teclado sin detener nada en código [`#async`](#async): `#async $input("…")` lee en segundo plano mientras el programa sigue.

### Pausa por entrada

```gbn
$pause() -- El código se detiene aquí
```

---

## 21. Compilación a ejecutable

`--c`/`--fc` generan un ejecutable standalone con PyInstaller. **Ninguna de las dos flags ejecuta tu script para que lo veas** — lo único que se imprime es la ruta del ejecutable resultante, o un mensaje explicando por qué se saltó la compilación.

```bash
Gybin mi_script.gbn --c
```

El intérprete no tiene un modo separado de "solo revisar sintaxis" - es un intérprete que recorre el árbol de sintaxis directamente, así que "revisar errores" y "ejecutar el script" son técnicamente la misma operación. `--c` igual necesita saber si el script falla, así que lo corre una vez internamente con toda la salida (stdout/stderr) completamente silenciada — nada de lo que imprime o hace se muestra jamás, y sus efectos no se filtran a nada que se imprima después. `--fc` se salta hasta eso: nunca toca el script en absoluto, y compila incondicionalmente.

| Flag | ¿Ejecuta el script? | ¿Compila si hay error? |
|------|----------------------|--------------------------|
| `--c` | Completamente silenciado (solo para revisar errores) | No - imprime `Compilation skipped...` y sale |
| `--fc` | Nunca | Sí, siempre |

### `--n`, `--ad`, `--i`

```bash
Gybin juego.gbn --c --n MiJuego --ad assets/config.json --i icono.ico
```

- `--n NOMBRE` — nombre personalizado para el ejecutable compilado (por defecto: el nombre del propio script, sin extensión).
- `--ad RUTA[=DESTINO]` — empaqueta un archivo o carpeta extra en el ejecutable. Se puede repetir. `DESTINO` es la carpeta de destino dentro del empaquetado (por defecto: `.`).
- `--i RUTA_ICONO` — ícono para el ejecutable (`.ico` en Windows, `.icns` en macOS).

### Empaquetado automático de imports

Todo archivo traído con `@use` o `@from ... @as` - a cualquier profundidad (incluyendo imports transitivos), y de cualquier extensión soportada - se detecta automáticamente y se embebe en el ejecutable. El programa compilado queda completamente autocontenido: no necesita los archivos `.gbn` originales para correr.

`stdutils.gbn` también se embebe dentro del ejecutable y nunca se copia junto a él como archivo externo - esto es intencional: como se carga automáticamente en cada ejecución, una copia externa editable sería un riesgo de inyección de código para un binario compilado.

Si compilas con `--nstdu` (`Gybin juego.gbn --c --nstdu`), la decisión queda fijada dentro del ejecutable: nunca importa la biblioteca estándar, no se incluye con él, y nada de lo que se pase por su línea de comandos puede volver a activarla. La comprobación previa a la compilación también se ejecuta sin `stdutils`, de modo que un script que la necesite se rechaza (`--fc` lo compila de todos modos).

Si PyInstaller no está disponible, se genera un wrapper bash (`.bat` en Windows) que invoca al intérprete directamente:

```bash
#!/usr/bin/env bash
exec Gybin "mi_script.gbn" "$@"
```

> ! Un script cuyo propio nombre de archivo contenga `:` compila bien como punto de entrada. Pero un archivo que ese script *importe* y cuyo nombre contenga `:` no se puede empaquetar - `--add-data` de PyInstaller usa `:` como separador SOURCE/DEST — recibirás una advertencia clara al compilar si esto pasa, y solo ese archivo se salta en vez de fallar toda la compilación.

---

## 22. Advertencias y análisis estático

Al ejecutar con `--w`, el motor activa un análisis post-ejecución que reporta:

- **Variables declaradas pero nunca leídas**
- **Funciones definidas pero nunca llamadas**
- **Funciones con cuerpo vacío**
- **Clases definidas pero nunca instanciadas**
- **Clases con cuerpo vacío**
- **Enums definidos pero nunca usados**
- **Variables multi-tipo con más de 3 tipos distintos usados**
- **Asignaciones sospechosas** (tipo declarado distinto al tipo real del valor)
- **Posibles memory leaks**: contenedores globales con más de 256 elementos nunca leídos

Las advertencias se imprimen en `stderr` con el formato:

```
Warning: archivo.gbn:42: Variable 'x' is declared but never read
```

> Las variables cuyos nombres empiezan con `_` son ignoradas por el analizador (convención de "intencionalmente no usado").

> Puede que recibas advertencias de código que nunca escribiste, pertenecen a código sin usar de librerías importadas 

---

## 23. Reglas y buenas prácticas

### El operador `$`

`$` es **obligatorio** para:
- Leer el valor de una variable: `$hp`
- Llamar a una función: `$print(...)`, `$add(1, 2)`
- Instanciar una clase: `$Player("Juan")`
- Asignar a una variable existente: `$hp = 50`
- Acceso encadenado: `$p.damage(30)`

`$` **no** se usa en:
- La declaración inicial (`var hp: int = 100`)
- El acceso a campos de objeto tras el punto (`$p.hp`, no `$p.$hp`)
- Los nombres de parámetros en la firma de funciones

### Scope

Las variables declaradas dentro de un bloque (función, bucle, condicional) son locales a ese bloque. Redefinir en un ámbito interior una variable del exterior puede causar conflictos:

```gbn
var global: int = 100

func test() -> NULL
    var global: int = 50  -- redefinición local
    $print($global)       -- error: ambigüedad de scope
end
```

Se recomienda usar nombres distintos para variables locales que coexisten con variables globales del mismo nombre.

### Uso de `any`

`any` desactiva la verificación de tipo. Se recomienda usarlo únicamente cuando sea estrictamente necesario, como en variables que almacenan valores de tipo desconocido en tiempo de declaración.

### Inicialización de colecciones

Siempre inicializa arrays y dicts con `[]` o `{}` si planeas operar sobre ellos inmediatamente. Usar `NULL` como valor inicial y luego intentar añadir elementos sin asignar primero una colección real producirá un error.

```gbn
-- Correcto:
var items: array[Item] = []
$items.append($Item("Sword"))

-- Problemático si se usa append antes de asignar:
var items: array[Item] = NULL
$items.append($Item("Sword"))  -- error
```

### Cierre de bloques con `end`

Todo bloque (`func`, `class`, `if`, `while`, `for`, `try`, `match`) debe cerrarse con `end`. Un bloque sin cerrar produce un `SyntaxError`.

> ! Si bien se puede escribir fuera de funciones, se recomienda que la mayor parte del script se organice en funciones.

### Sangría

> ! La sangría en el lenguaje no es necesaria; se recomienda usar de todas formas para legibilidad y organización, sin embargo quitarla puede repercutir positivamente al rendimiento en proyectos grandes.
