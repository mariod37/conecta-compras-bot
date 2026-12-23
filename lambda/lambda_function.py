"""Conecta Company - Consulta de compras por DNI (Lex V2 + DynamoDB).

Intent: ConsultarCompras
Ranuras: dni (AMAZON.AlphaNumeric), telefono (AMAZON.AlphaNumeric, ultimos 4 digitos)

La identidad se verifica con DNI + ultimos 4 digitos del telefono.
Si no coinciden, la respuesta es generica (no revela si el DNI existe).
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

import boto3
from boto3.dynamodb.conditions import Key

TABLA = boto3.resource("dynamodb").Table(os.environ.get("TABLE_NAME", "ConectaCompras"))
MAX_INTENTOS = 3
ESTADOS_CON_ACCION = {"Pendiente", "Vencido"}


# ---------- utilidades ----------

def texto(mensaje):
    return {"contentType": "PlainText", "content": mensaje}


def valor(intent, ranura):
    slot = (intent.get("slots") or {}).get(ranura)
    if not slot or not slot.get("value"):
        return None
    v = slot["value"]
    return (v.get("interpretedValue") or v.get("originalValue") or "").strip()


def solo_digitos(s):
    return re.sub(r"\D", "", s or "")


def pesos(monto):
    try:
        return "$" + f"{int(float(monto)):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "$" + str(monto)


def fecha_ar(iso):
    try:
        a, m, d = iso.split("-")
        return f"{d}/{m}/{a}"
    except (AttributeError, ValueError):
        return iso or "-"


def hoy_ar():
    return datetime.now(timezone(timedelta(hours=-3))).date().isoformat()


def texto_vencimiento(iso):
    """'venció el dd/mm/aaaa' si la fecha ya pasó, 'vence el dd/mm/aaaa' si no."""
    if not iso:
        return ""
    verbo = "venció el" if str(iso) < hoy_ar() else "vence el"
    return f" ({verbo} {fecha_ar(iso)})"


def pedir_ranura(event, attrs, ranura, mensaje):
    intent = event["sessionState"]["intent"]
    intent["slots"][ranura] = None
    return {
        "sessionState": {
            "sessionAttributes": attrs,
            "dialogAction": {"type": "ElicitSlot", "slotToElicit": ranura},
            "intent": intent,
        },
        "messages": [texto(mensaje)],
    }


def delegar(event, attrs):
    return {
        "sessionState": {
            "sessionAttributes": attrs,
            "dialogAction": {"type": "Delegate"},
            "intent": event["sessionState"]["intent"],
        }
    }


def cerrar(event, attrs, mensajes, estado="Fulfilled"):
    intent = event["sessionState"]["intent"]
    intent["state"] = estado
    respuesta = {
        "sessionState": {
            "sessionAttributes": attrs,
            "dialogAction": {"type": "Close"},
            "intent": intent,
        }
    }
    if mensajes:
        # Un solo mensaje: el chat de Connect muestra solo el primero cuando Lex devuelve varios.
        respuesta["messages"] = [texto("\n\n".join(mensajes))]
    return respuesta


def buscar_cliente(dni):
    """Devuelve (perfil, compras) del cliente o (None, []) si no existe."""
    r = TABLA.query(KeyConditionExpression=Key("PK").eq(f"CLIENTE#{dni}"))
    perfil, compras = None, []
    for item in r.get("Items", []):
        if item.get("SK") == "PERFIL":
            perfil = item
        elif str(item.get("SK", "")).startswith("COMPRA#"):
            compras.append(item)
    compras.sort(key=lambda c: c.get("fecha_compra", ""), reverse=True)
    return perfil, compras


# ---------- validacion (mientras Lex pide las ranuras) ----------

def validar(event, attrs, intent):
    dni = solo_digitos(valor(intent, "dni"))
    tel = solo_digitos(valor(intent, "telefono"))

    if valor(intent, "dni") and not 7 <= len(dni) <= 8:
        return pedir_ranura(event, attrs, "dni",
                            "El DNI tiene que tener 7 u 8 números, sin puntos. ¿Me lo escribís de nuevo?")

    if valor(intent, "telefono") and len(tel) != 4:
        return pedir_ranura(event, attrs, "telefono",
                            "Necesito exactamente los últimos 4 números de tu teléfono.")

    if dni and len(tel) == 4:
        perfil, _ = buscar_cliente(dni)
        if not perfil or str(perfil.get("telefono_ult4", "")).zfill(4) != tel:
            intentos = int(attrs.get("intentos_verificacion", "0")) + 1
            attrs["intentos_verificacion"] = str(intentos)
            if intentos >= MAX_INTENTOS:
                # Se cierra como Fulfilled a proposito: con Failed, Connect toma la salida
                # de error del flujo y muestra "problemas tecnicos". El flujo deriva por "accion".
                attrs.update(accion="derivar", verificado="no", departamento="el área de Información financiera",
                             resumen="No pudo verificar su identidad para consultar compras")
                return cerrar(event, attrs, [
                    "No pudimos verificar tus datos. Te paso con una persona del área de Información financiera."
                ])
            intent["slots"]["telefono"] = None
            return pedir_ranura(event, attrs, "dni",
                                "Los datos no coinciden con nuestros registros. "
                                "Revisá el DNI y volvé a escribirlo.")
    return delegar(event, attrs)


# ---------- respuesta final ----------

def responder(event, attrs, intent):
    dni = solo_digitos(valor(intent, "dni"))
    perfil, compras = buscar_cliente(dni)
    nombre = (perfil or {}).get("nombre", "").split(" ")[0] or "Hola"
    attrs["intentos_verificacion"] = "0"
    attrs["verificado"] = "si"

    if not compras:
        attrs.update(accion="resuelto", tiene_pendientes="no",
                     resumen=f"Cliente {dni} sin compras registradas")
        return cerrar(event, attrs, [f"{nombre}, no tenés compras registradas con nosotros."])

    lineas = [
        f"• {c.get('curso')}: {pesos(c.get('monto'))} — {c.get('estado')}"
        + (texto_vencimiento(c.get("vencimiento")) if c.get("estado") in ESTADOS_CON_ACCION else "")
        for c in compras
    ]
    pendientes = [c for c in compras if c.get("estado") in ESTADOS_CON_ACCION]
    mensajes = [f"{nombre}, encontré {len(compras)} compra(s):\n" + "\n".join(lineas)]

    if pendientes:
        total = sum(float(c.get("monto") or 0) for c in pendientes)
        attrs.update(accion="derivar", tiene_pendientes="si", departamento="el área de Información financiera",
                     resumen=f"Cliente {dni}: {len(pendientes)} pago(s) pendiente(s) o vencido(s) por {pesos(total)}")
        mensajes.append(f"Tenés {len(pendientes)} pago(s) pendiente(s) o vencido(s) por {pesos(total)}. "
                        "Te paso con el área de Información financiera para regularizarlo.")
    else:
        en_revision = [c for c in compras if c.get("estado") == "En revisión"]
        attrs.update(accion="resuelto", tiene_pendientes="no",
                     resumen=f"Cliente {dni}: sin deuda" + (f", {len(en_revision)} pago(s) en revisión" if en_revision else ""))
        if en_revision:
            mensajes.append(f"Tenés {len(en_revision)} pago(s) en revisión: se acreditan dentro de las 48 horas hábiles. "
                            "No tenés deudas pendientes.")
        else:
            mensajes.append("Todas tus compras están al día. ¡Gracias por elegirnos!")
    return cerrar(event, attrs, mensajes)


def lambda_handler(event, context):
    intent = event["sessionState"]["intent"]
    attrs = event["sessionState"].get("sessionAttributes") or {}
    print(json.dumps({"intent": intent["name"], "origen": event.get("invocationSource")}, ensure_ascii=False))

    if intent["name"] != "ConsultarCompras":
        return delegar(event, attrs)
    if event.get("invocationSource") == "DialogCodeHook":
        return validar(event, attrs, intent)
    return responder(event, attrs, intent)
