# Conecta Company · Bot de consulta de compras

Chatbot de atención al cliente en **Amazon Connect** que, además de un menú de autoservicio, **verifica la identidad del cliente y le informa el estado de sus compras** consultando una base de datos en tiempo real. Si el cliente tiene pagos pendientes o vencidos, lo deriva a un agente con un resumen del caso.

**Stack:** Amazon Connect · Amazon Lex V2 · AWS Lambda (Python 3.12) · Amazon DynamoDB · Amazon S3 · IAM

![Arquitectura](docs/arquitectura.png)

> Todos los datos de clientes son **ficticios**: los DNI empiezan con 99 y los emails son `@ejemplo.com`.

---

## Qué resuelve

Una empresa de capacitación (Conecta Company) recibe muchas consultas del tipo *"¿debo algo?"* o *"¿se acreditó mi pago?"*. Hoy las atiende un agente que busca el dato a mano. Con este bot:

- El cliente consulta **solo, a cualquier hora**, desde el chat del sitio.
- Antes de mostrar nada, el bot **verifica la identidad** con DNI y los últimos 4 números del teléfono.
- Si está todo al día, **resuelve sin intervención humana**.
- Si hay algo pendiente, **deriva a Información financiera** y el agente recibe un resumen (cuántos pagos y por cuánto), sin tener que volver a preguntar.

## Cómo funciona

1. El cliente abre el chat del sitio (widget de Amazon Connect, sitio estático en S3).
2. El flujo de Connect `FlujoConectaCompras` le pasa la conversación al bot de Lex.
3. El intent `ConsultarCompras` pide el **DNI** y los **últimos 4 del teléfono**. Mientras los pide, Lex llama a la Lambda (*dialog code hook*) para validarlos.
4. La Lambda hace una `Query` a DynamoDB por `PK = CLIENTE#<dni>` y compara el teléfono.
5. Con los datos verificados, la Lambda (*fulfillment*) arma la respuesta y deja atributos de sesión: `accion`, `resumen`, `tiene_pendientes`, `verificado`.
6. El flujo lee `$.Lex.SessionAttributes.accion`: si es `derivar`, guarda el resumen como atributo de contacto y pasa a la cola; si no, vuelve al menú.

### Ejemplo de conversación

```
Cliente:  mis compras
Bot:      Para consultar tus compras necesito verificar tu identidad. ¿Cuál es tu número de DNI? Escribilo sin puntos.
Cliente:  99000001
Bot:      Gracias. ¿Cuáles son los últimos 4 números de tu teléfono registrado?
Cliente:  1824
Bot:      Lucía, encontré 2 compra(s):
          • AWS: $180.000 — Pagado
          • Datos: $220.000 — Pendiente (venció el 12/04/2026)

          Tenés 1 pago(s) pendiente(s) o vencido(s) por $220.000. Te paso con el área de Información financiera para regularizarlo.
Sistema:  Te derivamos con el área de Información financiera. Aguardá unos instantes, por favor.
```

## Decisiones de diseño

| Decisión | Por qué |
|---|---|
| Verificar con DNI **y** últimos 4 del teléfono | Con el DNI solo, cualquiera podría ver las compras de otra persona. |
| Mensaje genérico si los datos no coinciden | "Los datos no coinciden" no revela si el DNI existe en la base (evita enumeración de clientes). |
| Máximo 3 intentos y luego derivar | Limita los intentos de adivinar datos y no deja al cliente trabado. |
| Ranuras `dni` y `telefono` **ofuscadas** | Los valores no quedan legibles en los logs de conversación de Lex. |
| La Lambda **no registra** DNI ni teléfono | Los logs de CloudWatch solo guardan el intent y el origen de la llamada. |
| Tipo `AMAZON.AlphaNumeric` para el teléfono | Con un tipo numérico se pierde el 0 inicial (`0488` → `488`). |
| Rol de IAM de **solo lectura** sobre una tabla | Mínimo privilegio: la Lambda solo puede `Query` y `GetItem` en `ConectaCompras` ([política](docs/politica-iam-lambda.json)). |
| Derivar **solo** cuando hay algo pendiente | El agente recibe únicamente los casos que necesitan una persona. |
| Diseño de tabla única en DynamoDB | `PK = CLIENTE#dni`, `SK = PERFIL` o `COMPRA#fecha#nn`: una sola `Query` trae el perfil y todas las compras, ordenadas por fecha. |

## Problemas que encontré y cómo los resolví

**1. Al tercer intento fallido el chat decía "Estamos teniendo problemas técnicos".**
La Lambda cerraba el intent con estado `Failed`. El bloque *Get customer input* de Connect toma la salida de **Error** cuando un intent de Lex V2 no queda cumplido, y esa salida mostraba el mensaje de problemas técnicos.
**Solución:** cerrar con `Fulfilled`, marcar `verificado=no` y `accion=derivar`, y que el flujo derive por el atributo.
Fuentes: [Get customer input (Connect)](https://docs.aws.amazon.com/connect/latest/adminguide/get-customer-input.html) · [Formato de respuesta de Lambda para Lex V2](https://docs.aws.amazon.com/lexv2/latest/dg/lambda-response-format.html)

**2. El chat mostraba solo la primera parte de la respuesta.**
La Lambda devolvía dos mensajes (la lista de compras y el aviso de deuda) y en el widget de chat solo aparecía el primero.
**Solución:** unir los textos en un único mensaje.

**3. Vencimientos que ya habían pasado se mostraban como "vence el…".**
**Solución:** la Lambda compara la fecha con el día de hoy en Argentina (UTC−3) y escribe "venció el" o "vence el".

## Pruebas

Probadas desde el chat del sitio, como un cliente:

| Caso | DNI | Últimos 4 | Resultado esperado | Estado |
|---|---|---|---|---|
| Pago pendiente | 99000001 | 1824 | Lista las compras y deriva con el resumen | ✅ |
| Todo pagado | 99000002 | 2286 | "Todas tus compras están al día" y vuelve al menú | ✅ |
| Sin compras | 99000003 | 0488 | "No tenés compras registradas" | ✅ |
| Pago vencido | 99000004 | 1535 | Muestra "venció el…" y deriva | ✅ |
| Pago en revisión | 99000005 | 8279 | Informa acreditación en 48 h hábiles, sin derivar | ✅ |
| Teléfono incorrecto | 99000002 | 1111 | "Los datos no coinciden" (no revela que el DNI existe) | ✅ |
| 3 intentos fallidos | 99000002 | 1111 ×3 | Deriva a Información financiera, sin mensaje de error | ✅ |
| DNI con puntos | 99.000.002 | 2286 | Lo acepta | ✅ |
| Frase libre | — | — | "quiero saber si debo algo" activa la consulta | ✅ |

## Estructura del repositorio

```
├── lambda/lambda_function.py          Validación y respuesta (Lex V2 code hooks)
├── lex/ConectaCompanyBotCompras-LexJson.zip   Exportación del bot (importable en Lex V2)
├── connect/FlujoConectaCompras.json   Flujo de contacto (importable en Connect)
├── data/conecta-compras-datos.csv     Datos ficticios: 20 clientes, 40 compras
├── web/index.html, web/styles.css     Sitio estático con el widget de chat
└── docs/                              Diagrama y política de IAM
```

Los identificadores de la cuenta (ID de cuenta, instancia, cola, bot y widget) están reemplazados por marcadores como `<ACCOUNT_ID>` o `<SNIPPET_ID>`.

## Cómo desplegarlo

<details>
<summary>Ver los 6 pasos para reproducirlo en una cuenta de AWS</summary>

1. **DynamoDB:** subí `data/conecta-compras-datos.csv` a un bucket privado y usá *Importar desde S3* para crear la tabla `ConectaCompras` (clave de partición `PK`, clave de ordenación `SK`, ambas String, capacidad bajo demanda). [Documentación](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/S3DataImport.HowItWorks.html)
2. **Lambda:** creá una función Python 3.12 con `lambda/lambda_function.py`, variable de entorno `TABLE_NAME=ConectaCompras` y la política de `docs/politica-iam-lambda.json` en su rol.
3. **Lex V2:** importá `lex/ConectaCompanyBotCompras-LexJson.zip`, asociá la Lambda al idioma `es_419` del alias, compilá, creá una versión y un alias.
4. **Connect:** agregá el bot a la instancia (*Flujos → Amazon Lex*), importá `connect/FlujoConectaCompras.json`, elegí la cola y el bot en los bloques, y publicá.
5. **Widget:** creá un widget de chat con ese flujo, habilitá el dominio del sitio y pegá el código en `web/index.html`. [Documentación](https://docs.aws.amazon.com/connect/latest/adminguide/add-chat-to-website.html)
6. **Sitio:** subí `web/` a un bucket con alojamiento de sitio web estático.

</details>

## Costo

Lex, Lambda y DynamoDB bajo demanda cobran por uso: con el bot sin tráfico, el costo es prácticamente cero. Connect cobra por mensaje de chat.

## Próximos pasos

- Activar la seguridad con JWT en el widget para firmar las sesiones de chat.
- Pasar la infraestructura a código (AWS SAM o CloudFormation).
- Pruebas automáticas de la Lambda con `pytest` y un mock de DynamoDB.
- Mostrar en el panel del agente (CCP) el resumen de la consulta con una vista personalizada.

## Más documentación

- [Ofuscar valores de ranuras en los logs de Lex V2](https://docs.aws.amazon.com/lexv2/latest/dg/monitoring-obfuscate.html)

---

Desarrollado con asistencia de Claude Code. Diseño, pruebas y configuración en AWS: Fernando da Silva.

**Autor:** Fernando da Silva · Proyecto realizado al finalizar Amazon Connect Academy Argentina (2026) · [LinkedIn](https://www.linkedin.com/in/ferdadev)
