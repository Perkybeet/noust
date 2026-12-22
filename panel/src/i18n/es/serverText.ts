import type { serverText as en } from "../en/serverText";
import type { Catalog } from "../types";

/** Las frases que el servidor dice con un código, en español. Ver `en/serverText.ts`. */
export const serverText: Catalog<typeof en> = {
  actors: {
    through_central: {
      text: "{person} (desde la central {central})",
    },
  },
  approvals: {
    asked_approved: {
      text: "Esto necesita la aprobación de una segunda persona, seas quien seas. La solicitud {request} está aprobada: envía la llamada otra vez con ella ahora.",
      hint: "Una vez aprobada, envía exactamente la misma llamada otra vez con la cabecera {header}: {request}, en menos de {minutes} minutos.",
    },
    asked_waiting: {
      text: "Esto necesita la aprobación de una segunda persona, seas quien seas. La solicitud {request} espera a que la decida una cuenta con uno de estos roles: {approvers}.",
      hint: "Una vez aprobada, envía exactamente la misma llamada otra vez con la cabecera {header}: {request}, en menos de {minutes} minutos.",
    },
    central_missing: {
      text: "Esto necesita la aprobación de una segunda persona en la central.",
      hint: "Pídela en la central y repite la llamada a través de ella cuando esté aprobada.",
    },
    held_by_policy_assistant: {
      text: "Esta llamada espera a que una persona la apruebe: la política de aprobación de este servidor lo pide cuando el asistente integrado cambia {permission} en el entorno {environment}. La solicitud {request} está esperando.",
      hint: "Una vez aprobada, envía exactamente la misma llamada otra vez con la cabecera {header}: {request}, en menos de {minutes} minutos.",
    },
    held_by_policy_token: {
      text: "Esta llamada espera a que una persona la apruebe: la política de aprobación de este servidor lo pide cuando un token cambia {permission} en el entorno {environment}. La solicitud {request} está esperando.",
      hint: "Una vez aprobada, envía exactamente la misma llamada otra vez con la cabecera {header}: {request}, en menos de {minutes} minutos.",
    },
    never_assistant_floor: {
      text: "El asistente integrado no hace esto por su cuenta, diga lo que diga la política de aprobación.",
      hint: "Lo hace una persona desde la consola, en su propia sesión. Este límite no se puede configurar.",
    },
    never_by_policy_assistant: {
      text: "La política de aprobación de este servidor no deja que el asistente integrado cambie {permission} en el entorno {environment}.",
      hint: "Quien tenga el permiso security.manage cambia la política, en modo sudo. Una persona puede hacer esta llamada desde la consola.",
    },
    never_by_policy_token: {
      text: "La política de aprobación de este servidor no deja que un token cambie {permission} en el entorno {environment}.",
      hint: "Quien tenga el permiso security.manage cambia la política, en modo sudo. Una persona puede hacer esta llamada desde la consola.",
    },
    reason_required: {
      text: "Di por qué: esta llamada necesita la aprobación de una segunda persona y un motivo.",
      hint: "Envía el motivo en la cabecera {header} (codificado en porcentaje).",
    },
  },
  assistant: {
    act: {
      activate_release: {
        text: "Activar la versión {release_id} de {domain}",
      },
      cancel_job: {
        text: "Cancelar la tarea {job_id}",
      },
      create_backup: {
        text: "Hacer una copia de {domain}",
      },
      deploy_application: {
        text: "Actualizar {domain}",
      },
      operation: {
        text: "{summary} ({method} {path})",
      },
      renew_certificate: {
        text: "Renovar el certificado de {domain}",
      },
      restart_application: {
        text: "Reiniciar {domain}",
      },
      rollback_application: {
        text: "Volver a una copia de {domain}",
      },
      start_application: {
        text: "Iniciar {domain}",
      },
      stop_application: {
        text: "Detener {domain}",
      },
    },
    limit: {
      actions: {
        text: "El asistente ya hizo {limit} cambios en la última hora, el máximo que puede",
        hint: "Espera un poco, o haz tú el cambio. Quien tenga el permiso settings.manage puede subir este límite en los ajustes del asistente.",
      },
      actions_near: {
        text: "El asistente ha hecho {used} de los {limit} cambios que puede hacer en una hora",
      },
      conversation_spend: {
        text: "Esta conversación llegó a su límite de gasto de {limit} {currency}",
        hint: "Empieza una conversación nueva. Quien tenga el permiso settings.manage puede subir este límite en los ajustes del asistente.",
      },
      conversation_spend_near: {
        text: "Esta conversación ha gastado {used} de sus {limit} {currency}",
      },
      estimated: {
        text: "El proveedor no dice cuántos tokens usó, así que se estiman a partir de los caracteres",
      },
      input_tokens: {
        text: "Esta conversación llegó a su límite de {limit} tokens de entrada",
        hint: "Empieza una conversación nueva. Quien tenga el permiso settings.manage puede subir este límite en los ajustes del asistente.",
      },
      input_tokens_near: {
        text: "Esta conversación ha usado {used} de sus {limit} tokens de entrada",
      },
      month_spend: {
        text: "El asistente llegó a su límite de gasto de este mes, {limit} {currency}",
        hint: "El mes vuelve a empezar el día 1, en UTC. Quien tenga el permiso settings.manage puede subir este límite en los ajustes del asistente.",
      },
      month_spend_near: {
        text: "El asistente ha gastado {used} de sus {limit} {currency} de este mes",
      },
      no_price: {
        text: "No hay precio para el modelo {model}, así que el gasto no tiene límite, solo los tokens",
        hint: "Añade su precio por millón de tokens en los ajustes del asistente para tener un límite de gasto.",
      },
      steps: {
        text: "El asistente se detuvo tras {limit} pasos en una sola respuesta",
        hint: "Pídele que siga si hace falta. Quien tenga el permiso settings.manage puede subir este límite en los ajustes del asistente.",
      },
      steps_near: {
        text: "El asistente ha dado {used} de los {limit} pasos que puede dar en una respuesta",
      },
    },
    off: {
      text: "Se apagó el asistente, así que lo que estaba haciendo se detuvo",
      hint: "Quien tenga el permiso settings.manage lo vuelve a encender en los ajustes del asistente.",
    },
    outcome: {
      other_call: {
        text: "La llamada que se hizo no es la que muestra la propuesta",
        hint: "El registro de auditoría tiene {made} bajo el identificador de esta propuesta, y la propuesta es {shown}. No se anota nada como hecho.",
      },
    },
    probe: {
      answers: {
        text: "El proveedor en {host} contesta",
      },
      memory_low: {
        text: "Esta máquina tiene {memory_gb} GB de memoria y ninguna GPU: un modelo que funcione en ella no tendrá sitio para investigar",
        hint: "Usa la API de un proveedor, o una máquina de tu red con GPU o al menos 16 GB. Noust no promete cómo iría un modelo aquí.",
      },
      model_missing: {
        text: "El proveedor contesta, pero su lista de modelos no incluye {model}",
        hint: "Compara el nombre del modelo con la lista del propio proveedor: los nombres que él da son los que funcionan.",
      },
      no_tools: {
        text: "El modelo {model} no hizo la llamada de prueba a una herramienta como pide el protocolo, así que el asistente puede explicar lo que le enseñes, pero no investigar ni actuar",
        hint: "Elige un modelo hecho para llamar a herramientas (la documentación del proveedor dice cuáles), o un servidor que las lea: vLLM necesita activar su analizador de llamadas.",
      },
      tools_ok: {
        text: "El modelo {model} hizo bien la llamada de prueba a una herramienta, así que el asistente puede investigar con él",
      },
    },
    proposal: {
      operation_mismatch: {
        text: "La ruta de la propuesta no es una llamada de la operación para la que es",
        hint: "Una propuesta guarda la plantilla de su operación, y su ruta tiene una parte de ruta por cada parámetro de ella.",
      },
      path_rewritten: {
        text: "Esa ruta no es de las que un navegador envía tal como están escritas",
        hint: "Una ruta con un '..', un '.', un '//' o una barra invertida se reescribe antes de enviarse, así que la llamada hecha no sería la que muestra la propuesta.",
      },
      why: {
        actions_limit: {
          text: "El asistente llegó al tope de cambios de esta hora, así que pregunta",
        },
        foreign_value: {
          text: "Lleva un valor que no es tuyo ni de Noust, así que pregunta aunque tu política lo dejara hacer solo",
        },
        needs_second: {
          text: "Esto pide la aprobación de una segunda persona, y tú no puedes ser la segunda",
        },
        needs_sudo: {
          text: "Esto pide que confirmes que eres tú (modo sudo), así que lo haces con tu propia sesión",
        },
        person_decides: {
          text: "Esto confirma algo que solo confirma una persona (un cambio de esquema, un despliegue pasada una congelación o la congelación misma), así que pregunta aunque tu política lo dejara hacer solo",
        },
        policy_alone: {
          text: "Tu política de aprobación deja que el asistente haga esto sin preguntar",
        },
        policy_propose: {
          text: "Tu política de aprobación: el asistente propone lo que cambia algo aquí",
        },
        read_outside: {
          text: "El asistente leyó en esta conversación un texto que escribió otra persona, así que pregunta aunque tu política lo dejara hacer solo",
        },
      },
    },
    provider: {
      bad_address: {
        text: "{address} no es la dirección base de un proveedor",
        hint: "Da la dirección hasta su versión inclusive, como https://api.example.org/v1, sin usuario, contraseña, consulta ni fragmento. La clave se da aparte.",
      },
      bad_reply: {
        text: "La respuesta del proveedor no se pudo leer como Chat Completions",
        hint: "Comprueba que la dirección es la de un servidor que habla el protocolo compatible con OpenAI y que acaba en su versión, como /v1.",
      },
      cancelled: {
        text: "Se canceló la petición al proveedor",
      },
      cut: {
        text: "El proveedor cortó su respuesta a medias",
        hint: "Inténtalo otra vez. Si con este modelo ocurre siempre, puede que el servidor del modelo se esté quedando sin memoria.",
      },
      destination_refused: {
        text: "El asistente no puede llamar a {host}: se resuelve en {address}, dentro de una red privada o interna",
        hint: "Si el modelo funciona de verdad ahí, añade el equipo a security.allow_private_hosts: eso dice que este servidor puede llamarlo.",
      },
      insecure_address: {
        text: "A {host} se llegaría por http:// sin cifrar, y así la clave y lo que el asistente lee de este servidor viajarían sin protección",
        hint: "Usa una dirección https://. Un modelo en esta máquina o en tu red puede usar http:// cuando su equipo está en security.allow_private_hosts.",
      },
      not_found: {
        text: "El proveedor respondió que algo no existe (HTTP {status}): {message}",
        hint: "Revisa el nombre del modelo y la dirección: debe acabar en la versión del proveedor, como /v1, y el modelo debe ser uno que el proveedor tenga.",
      },
      rate_limited: {
        text: "El proveedor está limitando la velocidad de sus respuestas (HTTP {status}) y siguió haciéndolo tras {tries} intentos",
        hint: "Espera un poco y vuelve a preguntar. Los límites se fijan en la cuenta del propio proveedor.",
      },
      redirected: {
        text: "El proveedor respondió con una redirección a {location}, que el asistente no sigue nunca",
        hint: "Usa la dirección a la que redirige, si es la correcta.",
      },
      rejected: {
        text: "El proveedor rechazó la petición (HTTP {status}): {message}",
        hint: "Sus propias palabras, arriba, dicen qué no aceptó. Un modelo que no está hecho para llamar a herramientas es una razón: la sonda dice si este las llama.",
      },
      reported_error: {
        text: "El proveedor comunicó un error en mitad de su respuesta: {message}",
      },
      server_error: {
        text: "El proveedor falló (HTTP {status}) y siguió fallando tras {tries} intentos: {message}",
        hint: "Inténtalo más tarde. Si sigue igual, la página de estado del proveedor dirá por qué.",
      },
      timeout: {
        text: "El proveedor no contestó en {seconds} segundos",
        hint: "Inténtalo otra vez. Un modelo en una máquina pequeña puede tardar más que eso en leer una conversación larga: uno más pequeño o más rápido contesta antes.",
      },
      too_large: {
        text: "La respuesta del proveedor pesa más de {megabytes} MB",
        hint: "Pide menos, o elige otro modelo.",
      },
      unauthorized: {
        text: "El proveedor rechazó la clave (HTTP {status}): {message}",
        hint: "Revisa la clave en los ajustes del asistente y que tenga permiso para usar el modelo.",
      },
      unreachable: {
        text: "No se pudo llegar al proveedor en {host}: {reason}",
        hint: "Comprueba que la dirección y el puerto son correctos y que el servidor del modelo está en marcha.",
      },
      unresolved: {
        text: "El nombre {host} no se resuelve en ninguna dirección",
        hint: "Revisa que la dirección esté bien escrita y que el DNS de este servidor pueda resolverla.",
      },
      never_a_provider: {
        text: "El asistente no puede llamar a {host}: se resuelve en {address}, una dirección que nunca es la de un proveedor",
        hint: "Tu consentimiento no alcanza a las direcciones de enlace local, donde responde el servicio de metadatos de una nube, ni a los alias de esta máquina. Usa la dirección del servidor del modelo en esta máquina o en tu red.",
      },
      not_a_model: {
        text: "El asistente no puede llamar a {host}:{port}: es el puerto de un servicio de esta máquina, no de un modelo",
        hint: "Tu consentimiento es para el servidor de un modelo. Arranca el modelo en otro puerto de esta máquina, o en otra máquina de tu red, y usa esa dirección.",
      },
    },
    refused: {
      not_offered: {
        text: "El asistente no tiene esto entre lo que puede hacer",
        hint: "Lo hace una persona en la consola.",
      },
      secret_value: {
        text: "La llamada lleva un secreto, y el asistente nunca maneja secretos",
        hint: "Ponlo tú en la consola: el asistente no ve el valor.",
      },
    },
    step: {
      application_logs: {
        text: "Leyó las últimas líneas del diario de {domain}",
      },
      deployment_log: {
        text: "Leyó el registro de la compilación del despliegue {deployment_id}",
      },
      diagnose_application: {
        text: "Leyó el diagnóstico de {domain}",
      },
      find_operation: {
        text: "Buscó la operación que hace: {query}",
      },
      fleet_apps: {
        text: "Leyó las aplicaciones de todos los servidores",
      },
      fleet_backups: {
        text: "Leyó las copias de todos los servidores",
      },
      fleet_certificates: {
        text: "Leyó los certificados de todos los servidores",
      },
      fleet_servers: {
        text: "Leyó los servidores de la flota",
      },
      fleet_updates: {
        text: "Leyó qué servidores tienen actualizaciones",
      },
      get_application: {
        text: "Leyó el estado de {domain}",
      },
      get_deployment: {
        text: "Leyó el despliegue {deployment_id}",
      },
      get_job: {
        text: "Leyó la tarea {job_id}",
      },
      job_log: {
        text: "Leyó el registro de la tarea {job_id}",
      },
      list_application_domains: {
        text: "Leyó los dominios de {domain}",
      },
      list_applications: {
        text: "Leyó la lista de aplicaciones",
      },
      list_backups: {
        text: "Leyó las copias de seguridad",
      },
      list_certificates: {
        text: "Leyó los certificados",
      },
      list_deployments: {
        text: "Leyó el historial de despliegues",
      },
      list_environment_variables: {
        text: "Leyó los nombres de las variables de {domain}, sin sus valores",
      },
      list_jobs: {
        text: "Leyó las tareas recientes",
      },
      list_projects: {
        text: "Leyó los proyectos",
      },
      list_releases: {
        text: "Leyó las versiones de {domain}",
      },
      list_teams: {
        text: "Leyó los equipos",
      },
      operation: {
        text: "Hizo la lectura {method} {path}",
      },
      search_docs: {
        text: "Buscó en la documentación: {query}",
      },
      server_health: {
        text: "Leyó la salud del servidor",
      },
    },
    turn: {
      account_busy: {
        text: "Ya tienes {limit} respuestas escribiéndose",
        hint: "Espera a que acabe una, o para una, y pregunta otra vez.",
      },
      busy: {
        text: "El asistente está contestando a todas las personas que puede a la vez",
        hint: "Prueba otra vez en un momento.",
      },
      failed: {
        text: "El asistente no pudo acabar esta respuesta: {reason}",
        hint: "Pregunta otra vez. Si pasa siempre, el registro de la consola dice por qué.",
      },
      interrupted: {
        text: "El servidor se reinició antes de que el asistente acabara esta respuesta",
        hint: "Pregunta otra vez: lo que ya había leído no se conserva.",
      },
      running: {
        text: "Esta conversación sigue contestando",
        hint: "Espera a que acabe, o cancélala.",
      },
      too_long: {
        text: "Esta respuesta tardó más de {minutes} minutos, así que el asistente se paró",
        hint: "Pregunta otra vez con algo más concreto, o míralo a mano.",
      },
    },
    unavailable: {
      account: {
        text: "El asistente actúa en nombre de una persona, y esto no es una cuenta",
        hint: "Entra con tu propia cuenta.",
      },
      off: {
        text: "El asistente está apagado",
        hint: "Quien tenga el permiso settings.manage puede encenderlo en los ajustes del asistente.",
      },
      permission: {
        text: "Tu rol no permite usar el asistente",
        hint: "Un administrador puede darte un rol que tenga assistant.use.",
      },
    },
  },
  authdns: {
    check: {
      ds_dangling: {
        text: "La zona superior tiene un registro DS para {zone}, y la zona no está firmada",
        hint: "Los resolutores que validan rechazan el dominio. Quita el DS en tu registrador, o firma la zona.",
      },
      ds_mismatch: {
        text: "El registro DS que la zona superior tiene para {zone} no es el de la clave de esta zona",
        hint: "Sustitúyelo en tu registrador por el de los pasos.",
      },
      ds_missing: {
        text: "La zona superior no tiene registro DS para {zone}, que está firmada",
        hint: "Añádelo en tu registrador, después de que hayan cambiado los servidores de nombres.",
      },
      no_public_answer: {
        text: "Ningún resolutor público respondió, así que no se pudo comprobar la delegación de {zone}",
        hint: "Comprueba la salida de este servidor al puerto 53 de los resolutores públicos.",
      },
      not_authoritative: {
        text: "{server} en {address} respondió, pero no como autoridad de {zone}",
        hint: "La zona aún no está cargada allí, o responde otro programa en el puerto 53.",
      },
      not_delegated: {
        text: "Los resolutores encuentran {found} para {zone}, no tus servidores de nombres",
        hint: "Cambia los servidores de nombres en tu registrador y espera a que pase su TTL.",
      },
      out_of_sync: {
        text: "{server} sirve el número de serie {serial} de {zone} y {primary} sirve {primary_serial}",
        hint: "Un secundario copia una zona unos segundos después de que el primario la cambie. Si dura, comprueba que el primario llega a él por el puerto 53.",
      },
      recurses: {
        text: "{server} en {address} responde preguntas sobre otros dominios",
        hint: "Un servidor de nombres abierto a la recursión puede usarse para atacar a otros. Noust DNS nunca lo hace: en esa dirección responde otro programa.",
      },
      silent: {
        text: "{server} en {address} no respondió por {zone}",
        hint: "El puerto 53 por UDP y TCP debe estar abierto a internet en {address}, en el cortafuegos y en el panel de tu proveedor.",
      },
    },
    delegation: {
      check: {
        text: "Comprueba que los resolutores encuentran tus servidores de nombres",
        hint: "Ejecuta: {command}",
      },
      ds: {
        text: "Cuando hayan cambiado los servidores de nombres, añade este registro DS a {zone} en tu registrador: {ds}",
        hint: "Escribe la etiqueta de la clave, el algoritmo, el tipo de resumen y el resumen en el orden que pida el formulario de tu registrador. Añadir el DS antes de que cambien los servidores de nombres hace que los resolutores que validan rechacen el dominio.",
      },
      glue: {
        text: "En tu registrador, da de alta {hosts} como servidores de nombres con estas direcciones: {addresses}",
        hint: "Un servidor de nombres dentro del dominio que sirve solo se encuentra por direcciones que guarda el propio registrador (registros glue). Tu registrador puede llamarlos registros de host o servidores de nombres hijos.",
      },
      nameservers: {
        text: "En tu registrador, pon como servidores de nombres de {zone}: {nameservers}",
        hint: "Busca servidores de nombres personalizados o delegación DNS en los ajustes del dominio. El cambio llega a los resolutores tras el TTL del registrador, a menudo unas horas y como mucho dos días.",
      },
      one_server: {
        text: "Solo un servidor de nombres responde por {zone}",
        hint: "Si cae, {zone} cae. Añade un secundario en otro servidor, en otra red, y nómbralo en la zona.",
      },
      same_network: {
        text: "{first} y {second} están en la misma red",
        hint: "Una caída allí se lleva a los dos. Pon uno de ellos en otra red.",
      },
    },
    warning: {
      amplification: {
        text: "Un servidor de nombres en internet puede usarse para inundar de tráfico a otras personas",
        hint: "Noust DNS nunca recursa, limita la velocidad con que responde a una dirección y entrega transferencias de zona solo a los servidores que nombras, lo que lo hace una mala herramienta para eso. Aun así responde en el puerto 53 a cualquiera, así que mantenlo actualizado.",
      },
      availability: {
        text: "Un servidor de nombres es un servicio del que depende todo internet: si cae, caen todos los nombres que sirve",
        hint: "Pon al menos dos, en servidores de redes distintas, y mantén actualizados sus sistemas operativos.",
      },
    },
  },
  callers: {
    person_only: {
      text: "Esto es para una persona: un token de acceso no puede hacerlo, tenga lo que tenga",
      hint: "Entra en la consola con tu propia cuenta.",
    },
  },
  controls: {
    asked_by_framework: {
      text: "El control {control} lo pide, y el marco de cumplimiento en vigor ({frameworks}) pide ese control, así que sigue activo mientras el marco lo esté y no se puede desactivar por sí solo.",
      hint: "Para desactivar el marco (Ajustes > Cumplimiento):\n  {command}",
    },
    asked_by_setting: {
      text: "El control {control} lo pide, y se activó en Ajustes > Cumplimiento (o con la línea de comandos). Se aplica a todo el mundo, sea cual sea su rol.",
      hint: "Para desactivarlo allí, o:\n  {command}",
    },
  },
  database_engines: {
    conflict_mysql: {
      text: "{installed} está instalado y {requested} no puede funcionar a su lado: comparten el puerto 3306, sus paquetes y /var/lib/mysql.",
      hint: "Quita {installed} primero si quieres sustituirlo.",
    },
    conflict_redis: {
      text: "{installed} está instalado y {requested} no puede funcionar a su lado: comparten el puerto 6379 y sus paquetes.",
      hint: "Quita {installed} primero si quieres sustituirlo.",
    },
    no_package_manager: {
      text: "Noust instala {engine} con apt, dnf o zypper, y este sistema no tiene ninguno.",
      hint: "Ejecútalo como instancia, un contenedor que no necesita gestor de paquetes ({command}), o instálalo con el gestor de paquetes de la distribución: Noust lo gestiona desde ahí.",
    },
    not_available: {
      text: "Noust no puede instalar {engine} en {system}",
      hint: "Ejecútalo como instancia, un contenedor que no necesita gestor de paquetes ({command}), o instálalo con el gestor de paquetes del sistema: Noust lo gestiona desde ahí.",
    },
    redis_not_shipped: {
      text: "{system} no incluye Redis",
      hint: "Instala Valkey en su lugar: ejecuta '{command}'.",
    },
    valkey_not_shipped: {
      text: "{system} no incluye Valkey",
      hint: "Valkey viene empaquetado desde Debian 13 y Ubuntu 24.04. Instala Redis en su lugar: ejecuta '{command}'.",
    },
  },
  database_servers: {
    default_app: {
      text: "{key} es la base de datos de la pila de una aplicación, así que no puede ser la predeterminada",
      hint: "La predeterminada es el motor del sistema o una instancia que Noust ejecuta. Crea una con: {command}",
    },
    default_not_ready: {
      text: "{key} está en estado {state}, así que todavía no puede ser la predeterminada",
      hint: "Espera a que termine y vuelve a elegirla.",
    },
    unknown: {
      text: "No existe ningún servidor de bases de datos {key}",
      hint: "Lístalos con: {command}",
    },
    unsupported_ended: {
      text: "{name} {version} no recibe correcciones de seguridad desde {end_of_life}",
      hint: "Úsala solo para una aplicación que la necesite y no la dejes expuesta a internet. Para continuar, confirma que aceptas ejecutarla: unsupported_ok en la API, --accept-unsupported en la línea de comandos.",
    },
    unsupported_ending: {
      text: "{name} {version} dejará de recibir correcciones de seguridad el {end_of_life}",
      hint: "Un servidor creado hoy funcionaría mucho tiempo sin ellas. Para continuar, confirma que lo aceptas: unsupported_ok en la API, --accept-unsupported en la línea de comandos.",
    },
  },
  databases: {
    account_taken: {
      text: "El usuario {user} de {engine} ya es de {owner}",
      hint: "Elige otro nombre de usuario: una aplicación nunca recibe las credenciales de otra.",
    },
    account_unavailable: {
      text: "El usuario {user} de {engine} no está disponible",
      hint: "El usuario de una base de datos se llama como el dominio de la aplicación, y en este servidor ya hay uno con ese nombre. Usa otro dominio o pide a quien administra el servidor que lo borre si ya no lo usa nada: {command}",
    },
    already_added: {
      text: "La base de datos {name} de {engine} ya está añadida a Noust",
    },
    database_taken: {
      text: "La base de datos {name} de {engine} ya es de {owner}",
      hint: "Elige otro nombre o crea la base de datos para esa aplicación.",
    },
    database_unavailable: {
      text: "La base de datos {name} de {engine} no está disponible",
      hint: "Elige otro nombre para la base de datos.",
    },
  },
  deploy_failure: {
    app_unhealthy: { text: "{domain} no superó la comprobación de arranque" },
    build_failed: { text: "No se pudo compilar la aplicación" },
    build_oom: { text: "La compilación se cerró por falta de memoria (código de salida 137)" },
    build_timeout: { text: "La compilación tardó más de {seconds} segundos y se detuvo" },
    install_failed: { text: "No se pudieron instalar las dependencias" },
    install_oom: { text: "La instalación de dependencias se quedó sin memoria y se cerró" },
    install_timeout: { text: "La instalación de dependencias tardó más de {seconds} segundos y se detuvo" },
    release_unhealthy: { text: "La versión {release} no superó la comprobación de arranque" },
    release_unhealthy_back: { text: "La versión {release} no superó la comprobación de arranque; la versión {previous} está activa de nuevo" },
    release_unhealthy_down: { text: "La versión {release} no superó la comprobación de arranque; la versión {previous} está activa de nuevo, pero tampoco responde" },
    rollback_unhealthy: { text: "{domain} no superó la comprobación de arranque tras volver atrás" },
    stack_back: { text: "La actualización de {domain} no superó la comprobación de arranque; los contenedores que estaban sirviendo vuelven a funcionar" },
    stack_back_down: { text: "La actualización de {domain} no superó la comprobación de arranque; los contenedores anteriores están de vuelta, pero tampoco responden" },
    stack_nothing_before: { text: "La actualización de {domain} no superó la comprobación de arranque; antes no había nada en marcha, así que no hay nada que recuperar" },
    stack_not_restored: { text: "La actualización de {domain} no superó la comprobación de arranque; lo que estaba sirviendo no se pudo recuperar por completo" },
    stack_unhealthy: { text: "La actualización de {domain} no superó la comprobación de arranque" },
  },
  deploy_here: {
    engine: {
      no_client: {
        text: "Esta imagen no trae el cliente de Docker",
        hint: "La imagen de la central lleva la línea de órdenes de Docker desde la 4.3: descarga la imagen actual y vuelve a crear el contenedor.",
      },
      ok: {
        text: "Docker {version} responde, habla la API {api} y tiene Compose {compose}",
      },
    },
    folder: {
      missing_inside: {
        text: "{folder} no existe dentro de este contenedor",
        hint: "Monta la carpeta en la central con la ruta que tiene en la máquina, {folder}:{folder}, y vuelve a crear el contenedor.",
      },
      missing_outside: {
        text: "Docker no encuentra {folder} en la máquina",
        hint: "La carpeta existe dentro de este contenedor con otra ruta que la que tiene fuera, así que lo que una pila guarde en ella acabaría en otro sitio. Móntala con la misma ruta en los dos lados, {folder}:{folder}, y vuelve a crear el contenedor.",
      },
      ok: {
        text: "{folder} es la misma carpeta dentro de este contenedor y en la máquina",
      },
      other: {
        text: "{folder} es otra carpeta en la máquina distinta de la que hay dentro de este contenedor",
        hint: "En la máquina hay otra cosa en {folder}. Monta la carpeta que quieres con la misma ruta dentro del contenedor, para que los dos lados nombren una sola carpeta.",
      },
      unverified: {
        text: "Noust no pudo comprobar {folder}: {reason}",
        hint: "La comprobación arranca un contenedor pequeño, de una imagen que la máquina ya tiene o que descarga. Lo que dijo Docker está arriba.",
      },
      unwritable: {
        text: "Noust no puede escribir en {folder}",
        hint: "Entrega la carpeta a la cuenta con la que se ejecuta la central, en la máquina: {command}",
      },
    },
    group: {
      denied: {
        text: "Noust se ejecuta como {user} y no puede usar el socket de Docker, que pertenece al grupo {group} ({gid})",
        hint: "Dale ese grupo al contenedor de la central: bajo su servicio en el archivo compose pon group_add con {gid} como entrada y vuelve a crearlo. El número se ve en la máquina con: {command}",
      },
      ok: {
        text: "Noust puede usar el socket de Docker, que pertenece al grupo {group}",
      },
    },
    setting: {
      off: {
        text: "Esta central no está configurada para desplegar en esta máquina",
        hint: "Añade {variable} al entorno del contenedor de la central, junto al socket de Docker, y vuelve a crearlo. Se pide ahí a propósito y la consola no puede hacerlo por ti.",
      },
      on: {
        text: "Esta central despliega contenedores en el Docker de esta máquina",
      },
      server: {
        text: "Este Noust es un servidor: despliega en esta máquina sin que haga falta pedírselo",
      },
    },
    socket: {
      found: {
        text: "El socket de Docker está montado en {socket}",
      },
      missing: {
        text: "No hay socket de Docker en {socket}",
        hint: "Monta el socket de la máquina en la central: añade {socket}:{socket} a los volúmenes de su archivo compose y vuelve a crear el contenedor.",
      },
    },
    unchecked: {
      docker: {
        text: "Aún sin comprobar: Docker no responde",
      },
      socket: {
        text: "Aún sin comprobar: el socket de Docker no se puede usar",
      },
    },
  },
  diagnose: {
    blue_green: {
      idle_failed: {
        text: "{serving} sirve en el puerto {port}; {idle} está {idle_state}; su último arranque falló, así que {serving} siguió sirviendo",
      },
      idle_failed_release: {
        text: "{serving} sirve la versión {release} en el puerto {port}; {idle} está {idle_state}; su último arranque falló, así que {serving} siguió sirviendo",
      },
      leftover: {
        text: "{unit}.service sigue en marcha junto a las instancias; la próxima activación se negará a arrancar blue en el puerto {port}",
      },
      no_instance: {
        text: "El modo sin cortes está activado, pero ninguna instancia consta como la que sirve",
      },
      off: {
        text: "No está en modo sin cortes",
      },
      serving: {
        text: "{serving} sirve en el puerto {port}; {idle} está {idle_state}",
      },
      serving_release: {
        text: "{serving} sirve la versión {release} en el puerto {port}; {idle} está {idle_state}",
      },
      upstream_mismatch: {
        text: "nginx envía al {upstream_port}, pero {serving} sirve en el {port}",
      },
      upstream_none: {
        text: "nginx no envía a ningún servidor, pero {serving} sirve en el {port}",
      },
    },
    cause: {
      certificate_expired: {
        text: "El certificado TLS de {domain} caducó el {expiry}.",
      },
      crash_loop: {
        text: "El proceso termina con el estado {status} al arrancar; mira las últimas líneas del diario más abajo.",
      },
      descriptors: {
        text: "La consola se quedó sin descriptores de archivo (Too many open files) mientras comprobaba {domain}, así que las comprobaciones que no pudo hacer no dicen nada de la aplicación. Reinicia la consola para liberarlos: {command}",
      },
      disk_full: {
        text: "El disco que contiene el directorio de aplicaciones está al {percent}%.",
      },
      nginx_status: {
        text: "La aplicación responde directamente, pero nginx devuelve {status} para {domain}; nginx no llega a la aplicación.",
      },
      nginx_unreachable: {
        text: "La aplicación responde directamente, pero nginx no puede conectar ({error}) para {domain}; nginx no llega a la aplicación.",
      },
      no_unit: {
        text: "No hay unidad de systemd para {unit}; nunca se arrancó o se quitó su unidad.",
      },
      oom: {
        text: "El kernel la mató por quedarse sin memoria (por el límite o por la máquina).",
      },
      oom_limit: {
        text: "El núcleo cerró {domain} por falta de memoria: su límite es {limit} y llegó a usar {peak}, así que necesita más de lo que se le permite. Sube el límite con: {command}",
      },
      oom_machine: {
        text: "El núcleo cerró {domain} por falta de memoria y no tiene límite de memoria, así que fue el servidor el que se quedó sin ella (llegó a usar {peak}). Libera memoria en el servidor, o dale a la aplicación un límite que pueda cumplir: {command}",
      },
      oom_machine_no_peak: {
        text: "El núcleo cerró {domain} por falta de memoria y no tiene límite de memoria, así que fue el servidor el que se quedó sin ella. Libera memoria en el servidor, o dale a la aplicación un límite que pueda cumplir: {command}",
      },
      oom_service_limit: {
        text: "El núcleo cerró {containers} de {domain} por falta de memoria: su límite es {limit}, así que necesita más de lo que se le permite. Sube el límite de memoria de ese servicio en el archivo compose (mem_limit o deploy.resources.limits.memory) y ejecuta: {command}",
      },
      oom_service_machine: {
        text: "El núcleo cerró {containers} de {domain} por falta de memoria y no tiene límite de memoria, así que fue el servidor el que se quedó sin ella. Libera memoria en el servidor, o dale al servicio un límite que pueda cumplir en el archivo compose (mem_limit o deploy.resources.limits.memory) y ejecuta: {command}",
      },
      oom_unit: {
        text: "systemd registra que la última ejecución de {domain} terminó porque el núcleo la cerró por falta de memoria. Mira su límite de memoria con: {command}",
      },
      port_elsewhere: {
        text: "Escucha en el {actual_port}, pero Noust enruta al {recorded_port}.",
      },
      port_silent: {
        text: "El proceso está en marcha, pero no escucha en el puerto {port}.",
      },
      docker_down: {
        text: "Docker dice que {domain} no está en marcha: sus contenedores no están sirviendo.",
      },
      unit_failed: {
        text: "La unidad no pudo arrancar (Result={result}, estado de salida {status}); mira las últimas líneas del diario más abajo.",
      },
      upstream_mismatch: {
        text: "nginx envía {domain} al {upstream_port}, pero la instancia {serving} escucha en el {port}.",
      },
      upstream_none: {
        text: "nginx no envía {domain} a ningún servidor, pero la instancia {serving} escucha en el {port}.",
      },
      worker: {
        text: "Los contenedores de este stack no están sanos: {summary}. Lo que imprimen está más abajo.",
      },
      worker_port: {
        text: "{domain} no publica ningún puerto, pero tiene registrado el {port}: quítalo con {command}.",
      },
    },
    certificate: {
      bad_expiry: {
        text: "La fecha de caducidad de {label} no se puede leer",
      },
      expired: {
        text: "El certificado de {label} caducó el {expiry}",
      },
      expires_one: {
        text: "El certificado de {label} caduca en 1 día",
      },
      expires_several: {
        text: "El certificado de {label} caduca en {days} días",
      },
      missing: {
        text: "TLS está activado para {domain}, pero no se encontró ningún certificado",
      },
      no_expiry: {
        text: "No se pudo leer la fecha de caducidad de {label}",
      },
      none: {
        text: "No se encontró ningún certificado para {domain}",
      },
      valid_one: {
        text: "El certificado de {label} es válido 1 día más",
      },
      valid_several: {
        text: "El certificado de {label} es válido {days} días más",
      },
    },
    check: {
      incomplete: {
        text: "No se pudo completar esta comprobación",
      },
    },
    containers: {
      no_app: {
        text: "No hay ninguna aplicación registrada",
      },
      publishes_port: {
        text: "El stack publica un puerto: se juzga como una web, más abajo",
      },
      worker: {
        text: "Un worker: {summary}",
      },
      worker_with_port: {
        text: "Un worker: {summary}; tiene registrado el puerto {port} y no publica ninguno. Quítalo con: {command}",
      },
    },
    descriptors: {
      exhausted: {
        text: "La consola se quedó sin descriptores de archivo mientras comprobaba",
      },
    },
    disk: {
      usage: {
        text: "{free} libres ({percent}% usado) en el sistema de archivos que contiene {path}",
      },
    },
    http_direct: {
      no_port: {
        text: "No hay puerto de servicio que sondear directamente",
      },
      status: {
        text: "HTTP {status} desde 127.0.0.1:{port}",
      },
      unreachable: {
        text: "No se pudo llegar a la aplicación directamente, en el puerto {port}",
      },
    },
    http_nginx: {
      status: {
        text: "HTTP {status} desde nginx para Host: {domain}",
      },
      unreachable: {
        text: "No se pudo llegar a nginx para {domain}",
      },
    },
    journal: {
      empty: {
        text: "No hay entradas en el diario de {unit_file}",
      },
      lines_one: {
        text: "Última línea del diario de {unit_file}",
      },
      lines_several: {
        text: "Últimas {count} líneas del diario de {unit_file}",
      },
      no_unit: {
        text: "No hay ninguna unidad llamada {unit} de la que leer el registro",
      },
      skipped_php: {
        text: "Aplicación PHP: se ejecuta en su pool de PHP-FPM, que se comprueba aparte; no hay unidad de la que leer el registro",
      },
      skipped_static: {
        text: "Sitio estático: lo sirve directamente el servidor web; no hay unidad de la que leer el registro",
      },
      unreadable: {
        text: "No se pudo leer el diario de {unit_file}",
      },
    },
    last_deployment: {
      cancelled: {
        text: "El último despliegue se canceló; lo que servía antes sigue sirviendo",
      },
      cancelled_by: {
        text: "El último despliegue lo canceló {actor}; lo que servía antes sigue sirviendo",
      },
      failed: {
        text: "El último despliegue falló",
      },
      failed_with: {
        text: "El último despliegue falló: {error}",
      },
      none: {
        text: "No hay ningún despliegue registrado para este dominio",
      },
      state: {
        text: "El último despliegue está {status}",
      },
      succeeded: {
        text: "El último despliegue salió bien",
      },
    },
    nginx_log: {
      clean: {
        text: "Ninguna línea del registro de errores de nginx menciona este dominio",
      },
      lines_one: {
        text: "Una línea del registro de errores de nginx menciona este dominio o un servidor de destino",
      },
      lines_several: {
        text: "{count} líneas del registro de errores de nginx mencionan este dominio o un servidor de destino",
      },
      unreadable: {
        text: "No se pudo leer {path}",
      },
    },
    oom: {
      containers_killed: {
        text: "El núcleo cerró {containers} de esta aplicación por falta de memoria: Docker lo registra en la última ejecución del contenedor",
      },
      found: {
        text: "El registro del kernel muestra actividad por falta de memoria en los últimos 7 días",
      },
      found_no_cgroup_v2: {
        text: "El registro del núcleo muestra actividad por falta de memoria en los últimos 7 días, y este servidor no puede decir de qué aplicación fue: no usa cgroup v2, donde el núcleo cuenta lo que mata por unidad",
      },
      found_no_file: {
        text: "El registro del núcleo muestra actividad por falta de memoria en los últimos 7 días, y este servidor no puede decir de qué aplicación fue: no se puede leer el memory.events de la unidad",
      },
      killed_one: {
        text: "El núcleo cerró esta aplicación por falta de memoria una vez desde que arrancó su unidad ({since})",
      },
      killed_several: {
        text: "El núcleo cerró esta aplicación por falta de memoria {count} veces desde que arrancó su unidad ({since})",
      },
      none: {
        text: "No hay procesos matados por falta de memoria en el registro del kernel en los últimos 7 días",
      },
      unit_result: {
        text: "systemd registra que la última ejecución de la unidad de esta aplicación terminó porque el núcleo la cerró por falta de memoria",
      },
      unreadable: {
        text: "No se pudo leer el registro del kernel",
      },
    },
    php_fpm: {
      config_refused: {
        text: "PHP-FPM rechaza su configuración; mira {command} más abajo.",
      },
      no_answer: {
        text: "El pool de PHP-FPM no responde a la comprobación de arranque; mira los errores de PHP más abajo.",
      },
      no_record: {
        text: "No hay registro de la aplicación",
      },
      ok: {
        text: "El pool de PHP-FPM responde ({service} {state})",
      },
      pool_disabled: {
        text: "El pool de PHP-FPM está desactivado (parado); arráncalo con {command}.",
      },
      pool_missing: {
        text: "Falta el archivo del pool de PHP-FPM {pool_file}; vuelve a desplegar con {command}.",
      },
      service_down: {
        text: "{service}, que ejecuta todos los pools de PHP, está {state}.",
      },
    },
    port: {
      elsewhere: {
        text: "La aplicación escucha en el {actual_port}, no en el puerto registrado, el {recorded_port}",
      },
      listening: {
        text: "El puerto {port} está a la escucha",
      },
      listening_process: {
        text: "El puerto {port} está a la escucha ({processes})",
      },
      not_recorded: {
        text: "No hay ningún puerto registrado para esta aplicación",
      },
      silent: {
        text: "Nada escucha en el puerto {port}",
      },
      skipped_php: {
        text: "Aplicación PHP: se ejecuta en su pool de PHP-FPM, que se comprueba aparte; no hay puerto que comprobar",
      },
      skipped_static: {
        text: "Sitio estático: lo sirve directamente el servidor web; no hay puerto que comprobar",
      },
    },
    docker: {
      not_asked: {
        text: "Docker mantiene viva esta aplicación aquí y juzga sus contenedores, que responden desde su propia red y no desde esta máquina: no hay nada que preguntar aquí",
      },
    },
    unit: {
      active: {
        text: "{unit_file} está activa (en marcha)",
      },
      active_unmanaged: {
        text: "{unit_file} está activa (en marcha) (no la gestiona Noust)",
      },
      failed: {
        text: "{unit_file} ha fallado (Result={result})",
      },
      docker_down: {
        text: "Docker dice que {domain} no está en marcha",
      },
      docker_ok: {
        text: "Docker mantiene viva {domain} aquí y dice que está en marcha",
      },
      failed_unmanaged: {
        text: "{unit_file} ha fallado (no la gestiona Noust) (Result={result})",
      },
      missing: {
        text: "No se encontró ninguna unidad de systemd para {unit}",
      },
      restarting: {
        text: "{unit_file} se está reiniciando ({restarts} reinicios hasta ahora)",
      },
      restarting_unmanaged: {
        text: "{unit_file} se está reiniciando (no la gestiona Noust) ({restarts} reinicios hasta ahora)",
      },
      skipped_php: {
        text: "Aplicación PHP: se ejecuta en su pool de PHP-FPM, que se comprueba aparte; no hay unidad",
      },
      skipped_static: {
        text: "Sitio estático: lo sirve directamente el servidor web; no hay unidad",
      },
      state: {
        text: "{unit_file} está en {active_state}/{sub_state}",
      },
      state_unmanaged: {
        text: "{unit_file} está en {active_state}/{sub_state} (no la gestiona Noust)",
      },
    },
    zero_downtime: {
      could: {
        text: "Sus actualizaciones la reinician en el sitio; podría actualizarse sin cortes",
      },
    },
  },
  docker: {
    compose: {
      missing: {
        text: "Docker Compose v2 no está instalado",
        hint: "Instala el complemento de Compose: {command}",
      },
      too_old: {
        text: "Docker Compose {version} no puede ensayar la adopción de una pila que ya funciona; con {needed} o posterior sí se puede",
        hint: "Basta con actualizar el complemento de Compose: desplegar y actualizar funcionan igual.",
      },
      v1: {
        text: "Solo está instalado Docker Compose 1 (docker-compose), y Noust necesita Compose v2, que es 'docker compose'",
        hint: "Instala Compose v2 como explica {url}.",
      },
      version: { text: "Docker Compose {version}" },
    },
    grants_unreadable: {
      text: "Docker no ha dicho qué se dio a los contenedores de la pila",
      hint: "Comprueba que el servicio funciona: systemctl status docker",
    },
    engine: {
      image_store: { text: "Las imágenes se guardan en el almacén de imágenes {store} ({driver})" },
      missing: {
        text: "Docker no está instalado en este servidor",
        hint: "Instálalo desde Servidor > Software, o ejecuta: {command}",
      },
      remote: { text: "Noust llega a Docker en {host}, no por un socket de esta máquina" },
      rootless: {
        text: "Este Docker funciona sin root: es de un solo usuario, y los contenedores que crea también",
      },
      socket: {
        text: "Noust llega a Docker por {socket}, que es de {owner}:{group} ({mode})",
      },
      too_old: {
        text: "Docker {version} habla la API {api}, y Noust necesita la API {minimum} o posterior",
        hint: "Actualiza Docker. Noust pregunta al motor qué API habla y funciona con cualquier motor desde la API {minimum}, también con el de un NAS.",
      },
      unreachable: {
        text: "Docker está instalado pero su demonio no responde: {reason}",
        hint: "Arráncalo con {command} y comprueba que la cuenta con la que corre Noust puede usar {socket}.",
      },
      version: { text: "Docker {version}, con la API {api}" },
    },
  },
  doctor: {
    config: {
      apps_dir_missing: {
        text: "Directorio de aplicaciones: no se encontró {path}",
      },
      apps_dir_ok: {
        text: "Directorio de aplicaciones: {path}",
      },
      file_missing: {
        text: "Archivo de configuración: no se encontró {path}",
      },
      file_ok: {
        text: "Archivo de configuración: {path}",
      },
      log_dir_missing: {
        text: "Directorio de registros: no se encontró {path}",
      },
      log_dir_ok: {
        text: "Directorio de registros: {path}",
      },
    },
    cpu: {
      below_floor: {
        text: "Procesadores: {amount} (Noust necesita al menos {floor} para funcionar)",
      },
      below_minimum: {
        text: "Procesadores: {amount} (un servidor se dimensiona para al menos {minimum})",
      },
      note: {
        text: "Noust y una compilación necesitan al menos uno.",
      },
      ok: {
        text: "Procesadores: {amount} (mínimo {minimum})",
      },
      unreadable: {
        text: "Procesadores: no se pudieron leer",
      },
    },
    cron: {
      without_environment: {
        text: "La tarea {name} de {domain} se ejecuta sin el .env ni las herramientas de la aplicación: se escribió antes de que una tarea los cargara",
      },
    },
    disk: {
      below_floor: {
        text: "Disco libre: {free} libres de {total} en {path}, por debajo de los {floor} que Noust necesita para funcionar",
      },
      below_minimum: {
        text: "Disco libre: {free} libres de {total} en {path}, por debajo de los {minimum} para los que se dimensiona un servidor",
      },
      note: {
        text: "'noust server cleanup' elimina lo que Noust puede demostrar que no se usa; cada release en disco conserva su código y sus dependencias.",
      },
      ok: {
        text: "Disco libre: {free} libres de {total} en {path} (mínimo {minimum})",
      },
      unreadable: {
        text: "Disco libre: no se pudo leer",
      },
    },
    limits: {
      default: {
        text: "{unit} no fija ningún límite de archivos abiertos, así que tiene el del sistema; una unidad escrita ahora recibe {new}",
      },
      old: {
        text: "{unit} está limitada a {limit} archivos abiertos, y una unidad escrita ahora recibe {new}",
      },
    },
    memory: {
      below_floor: {
        text: "Memoria: {amount}, por debajo de los {floor} que Noust necesita para funcionar",
      },
      below_floor_swap: {
        text: "Memoria: {amount}, swap {swap}, por debajo de los {floor} que Noust necesita para funcionar",
      },
      below_minimum: {
        text: "Memoria: {amount}, por debajo de los {minimum} para los que se dimensiona un servidor",
      },
      below_minimum_swap: {
        text: "Memoria: {amount}, swap {swap}, por debajo de los {minimum} para los que se dimensiona un servidor",
      },
      note: {
        text: "Las compilaciones son lo que necesita memoria; un archivo de swap deja que una que necesita más de la que tiene el servidor termine despacio en lugar de que la maten.",
      },
      ok: {
        text: "Memoria: {amount} (mínimo {minimum})",
      },
      ok_swap: {
        text: "Memoria: {amount}, swap {swap} (mínimo {minimum})",
      },
      unreadable: {
        text: "Memoria: no se pudo leer",
      },
    },
    names: {
      explain: {
        text: "Nada de esto deja de funcionar: Noust acepta los nombres antiguos mientras se sigan usando. 'noust setup rename' termina lo que se puede terminar sin reiniciar nada.",
      },
    },
    node: {
      not_needed: {
        text: "node: no instalado (solo lo necesitan las aplicaciones Node.js)",
      },
      npm_missing: {
        text: "npm: no instalado, aunque viene con Node.js",
      },
    },
    platform: {
      best_effort: {
        text: "{label}: con el mejor esfuerzo, no es una plataforma probada",
      },
      eol: {
        text: "{release} deja de recibir actualizaciones de seguridad el {date}",
      },
      explain: {
        text: "Las plataformas en las que Noust se instala están en docs/PLATFORMS.md",
      },
      pip_only: {
        text: "{label}: instalado con pip, no hay paquete para él",
      },
      supported: {
        text: "{label}: compatible",
      },
      unsupported: {
        text: "{label}: no es una plataforma para la que Noust declare soporte",
      },
    },
    port: {
      container: {
        text: "Puerto {port}: publicado por un contenedor ({holders})",
      },
      container_note: {
        text: "El proxy de otra plataforma o un stack de Compose lo ocupa, así que nginx no puede escuchar en él hasta que eso se detenga.",
      },
      free: {
        text: "Puerto {port}: libre (el servidor web aún no escucha en él)",
      },
      held: {
        text: "Puerto {port}: ocupado por {holders}, no por el servidor web",
      },
      held_note: {
        text: "Un certificado se pide por el puerto 80 y los sitios se sirven por el 443: el servidor web no puede arrancar mientras otro programa los ocupe.",
      },
      web_server: {
        text: "Puerto {port}: {holders}",
      },
    },
    program: {
      installed: {
        text: "{command}: instalado",
      },
      missing: {
        text: "{command}: no instalado",
      },
      optional_missing: {
        text: "{command}: no instalado (opcional)",
      },
      version: {
        text: "{command}: {version}",
      },
    },
    python: {
      missing: {
        text: "python3: no instalado, necesario para las aplicaciones Python",
      },
    },
    relays: {
      left: {
        text: "{domain}: {what}",
      },
      unread: {
        text: "Sin comprobar: {reason}",
      },
    },
    ssh: {
      github_connected: {
        text: "SSH de GitHub: conectado",
      },
      github_note: {
        text: "Añade tu clave a GitHub: https://github.com/settings/keys",
      },
      github_refused: {
        text: "SSH de GitHub: no configurado",
      },
      github_untested: {
        text: "SSH de GitHub: no comprobado aquí",
      },
      key_ok: {
        text: "Clave SSH: {path}",
      },
      no_key: {
        text: "Clave SSH: no encontrada",
      },
    },
    stapling: {
      site: {
        text: "{site} sigue pidiendo a nginx que grape respuestas OCSP, que Let's Encrypt dejó de dar en agosto de 2025: nginx avisa de ello en cada recarga. Noust vuelve a escribir el sitio sin eso la próxima vez que lo escribe (un despliegue, un cambio de sus dominios)",
      },
    },
    store: {
      monitor_closed: {
        text: "{unit} no puede escribir el almacén: su unidad solo le deja escribir en el directorio de estado, y el almacén está en {directory}. El monitor lo lee y falla en cada escritura; una unidad escrita ahora abre ese directorio, y el monitor la toma al arrancar de nuevo",
      },
      orphan: {
        text: "{path} es un archivo vacío que quedó donde iría el almacén: no es el almacén, y el traslado lo sustituye",
      },
      outside: {
        text: "El almacén de Noust está en {store}, fuera de {state}, el directorio de estado de este servidor: lo que mira solo ahí (una copia de ese directorio, una actualización del paquete) no lo encuentra",
      },
    },
    web_stack: {
      own_copy: {
        text: "La consola se ejecuta con la copia propia de Noust de sus paquetes, en {path}: los de este sistema son demasiado antiguos ({found})",
      },
      unneeded: {
        text: "La copia propia de Noust de los paquetes de la consola, en {path}, no se usa: los de este sistema ya bastan",
      },
    },
    web: {
      none: {
        text: "Servidor web: no instalado",
      },
      running: {
        text: "  Servicio {unit}: en marcha",
      },
      stopped: {
        text: "  Servicio {unit}: parado",
      },
      hash_bucket: {
        text: "  {directive}: sin definir, así que un nombre de dominio largo hace que nginx rechace toda su configuración",
      },
    },
  },
  features: {
    containers_only: {
      text: "{feature}: no disponible aquí, donde solo se despliegan contenedores",
      hint: "Esta central despliega contenedores en el Docker de su máquina (central.deploy_here = containers). {feature} necesita systemd o un servidor web en la máquina, y un contenedor no los tiene. Despliégalo en un servidor de tu flota: elige el servidor en la consola o ejecuta la orden contra un nodo.",
    },
    hub_only: {
      text: "{feature}: solo lo tiene una central que es un hub, y este Noust es un servidor",
      hint: "Un servidor despliega en su propia máquina sin que nadie se lo pida. Desplegar en el Docker de la máquina es cosa de un hub, la central en un contenedor, que no despliega nada hasta que se le dice.",
    },
    hub_role: {
      text: "{feature}: no disponible en esta central, que es un hub",
      hint: "Un hub (central.role = hub) gestiona otros servidores y no despliega nada por sí mismo. Elige el servidor en la consola o ejecuta la orden contra un nodo. En una máquina que también deba desplegar, ejecuta '{command}'; un contenedor no puede, no tiene nginx ni systemd.",
    },
    needs_host: {
      text: "Este Noust corre en un contenedor, así que ve el contenedor y no el servidor",
      hint: "Los procesos, los discos y los paquetes que podría enseñar son los de su propio contenedor, no los del servidor. Elige el servidor en la consola para ver los suyos.",
    },
    needs_journal: {
      text: "Esta máquina no tiene diario que leer",
      hint: "Noust lee el registro del sistema en journald (journalctl), que aquí no está.",
    },
    needs_package_manager: {
      text: "Esta máquina no tiene un gestor de paquetes que Noust sepa manejar",
      hint: "Noust lista y aplica las actualizaciones con apt, dnf o zypper, y aquí no hay ninguno.",
    },
    needs_root: {
      text: "Noust no se ejecuta como root en esta máquina",
      hint: "Cambiar el sistema exige root, y Noust se ejecuta aquí con una cuenta que no puede.",
    },
    needs_systemd: {
      text: "Esta máquina no usa systemd",
      hint: "Noust mantiene los servicios y los temporizadores con systemd, que un contenedor, o un sistema que arranca de otra forma, no tiene.",
    },
    needs_web_server: {
      text: "No hay ningún servidor web en esta máquina",
      hint: "Noust escribe sus sitios para nginx o Apache: instala uno desde Servidor > Software.",
    },
    needs_deploy_here: {
      text: "{feature}: esta central no usa el Docker de su máquina hasta que se le dice",
      hint: "El socket de Docker es root en la máquina, así que una central que lo tiene montado deja en paz lo que corre ahí hasta que se activa el despliegue aquí, fuera de la consola: añade NOUST_DEPLOY_HERE=containers al entorno de la central (mira la guía de desplegar donde corre la central) y vuelve a crear el contenedor. La comprobación de Desplegar en esta máquina mira la versión de Docker y no cambia nada.",
    },
  },
  fleet: {
    host_key: {
      bastion: {
        text: "{node} se alcanza a través de un bastión, así que esta central no puede preguntarle qué clave de host presenta",
        hint: "Su dirección responde solo a través del bastión. Lee la clave en el propio servidor (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub) y, si el servidor ha cambiado de verdad, quítalo y vuelve a añadirlo: noust node remove {node}",
      },
      fingerprint_malformed: {
        text: "Eso no es una huella de clave de host",
        hint: "Una huella es SHA256: seguido de 43 letras, dígitos, + y /, tal como la imprime ssh-keygen en el propio servidor: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub",
      },
      not_what_answers: {
        text: "{node} presenta la clave {presented}, no la clave {given} que indicaste, así que no se ha cambiado nada",
        hint: "O la clave del servidor ha vuelto a cambiar, o la dirección responde por otro servidor. Lee la clave en el propio servidor (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub) y vuelve a preguntar.",
      },
    },
    node_descriptors_exhausted: {
      text: "{node} se quedó sin descriptores de archivo",
      hint: "Su consola no puede abrir un archivo ni un socket hasta que se liberen algunos. En {node}, ejecuta: {command}. Después ejecuta 'noust setup doctor' allí: dice si la unidad de la consola aún tiene el límite de antes de la 4.3 (1024 archivos).",
    },
    options_object: { text: "Las opciones de una acción de flota son un objeto" },
    refused: {
      permission: {
        text: "Tu rol {role} no tiene el permiso {permission} en estos servidores",
        hint: "Pide a un responsable de seguridad de cada uno una cuenta con un rol que lo tenga, o que añadan ese permiso a tu rol allí.",
      },
    },
    route_credential: {
      text: "{node} ha rechazado esta llamada: pide una credencial propia, que una central no lleva",
      hint: "Haz la llamada en el propio {node}, con la credencial que pide. Todo lo demás de {node} sigue funcionando a través de la central.",
    },
  },
  fleet_job: {
    apps_restart: {
      single: { text: "Reiniciar aplicaciones en 1 servidor" },
      several: { text: "Reiniciar aplicaciones en {count} servidores" },
    },
    apps_update: {
      single: { text: "Actualizar aplicaciones en 1 servidor" },
      several: { text: "Actualizar aplicaciones en {count} servidores" },
    },
    backups_run: {
      single: { text: "Hacer copia de las aplicaciones ahora en 1 servidor" },
      several: { text: "Hacer copia de las aplicaciones ahora en {count} servidores" },
    },
    backups_verify: {
      single: { text: "Verificar las copias más recientes en 1 servidor" },
      several: { text: "Verificar las copias más recientes en {count} servidores" },
    },
    certs_renew: {
      single: { text: "Renovar certificados en 1 servidor" },
      several: { text: "Renovar certificados en {count} servidores" },
    },
    database_transfer: {
      single: { text: "Mover una base de datos a otro servidor" },
      several: { text: "Mover una base de datos a {count} servidores" },
    },
    dns_cluster: {
      single: { text: "Configurar el DNS de Noust en 1 servidor" },
      several: { text: "Configurar el DNS de Noust en {count} servidores" },
    },
    docker_images_check: {
      single: { text: "Buscar versiones nuevas de las imágenes en uso en 1 servidor" },
      several: { text: "Buscar versiones nuevas de las imágenes en uso en {count} servidores" },
    },
    index_refresh: {
      single: { text: "Recargar las listas de paquetes en 1 servidor" },
      several: { text: "Recargar las listas de paquetes en {count} servidores" },
    },
    noust_update: {
      single: { text: "Actualizar Noust en 1 servidor" },
      several: { text: "Actualizar Noust en {count} servidores" },
    },
    os_updates: {
      single: { text: "Aplicar actualizaciones del sistema en 1 servidor" },
      several: { text: "Aplicar actualizaciones del sistema en {count} servidores" },
    },
    placement_copy: {
      single: { text: "Copiar una aplicación a 1 servidor" },
      several: { text: "Copiar una aplicación a {count} servidores" },
    },
    placement_rollout: {
      single: { text: "Desplegar una aplicación en 1 servidor" },
      several: { text: "Desplegar una aplicación en {count} servidores" },
    },
    placement_ship: {
      single: { text: "Compilar en un servidor y ejecutar en otros, en 1 servidor" },
      several: { text: "Compilar en un servidor y ejecutar en otros, en {count} servidores" },
    },
    settings_apply: {
      single: { text: "Aplicar los ajustes de la flota en 1 servidor" },
      several: { text: "Aplicar los ajustes de la flota en {count} servidores" },
    },
  },
  fleet_settings: {
    backend_changed: {
      text: "El destino de copias {name} es {have} en este servidor y la flota lo quiere {want}",
      hint: "Ninguna ruta cambia el tipo de un destino: bórralo en ese servidor o dale otro nombre al de la flota.",
    },
    bad_mode: {
      text: "{mode} no es una forma en que un servidor pueda seguir los ajustes de la flota",
      hint: "Usa 'managed' para seguirlos o 'independent' para quedar fuera.",
    },
    bad_scope: {
      text: "{scope} no es un lugar donde se pueda fijar un ajuste de la flota",
      hint: "Usa 'fleet' para todos los servidores o 'node:<servidor>' para uno.",
    },
    field_not_text: {
      text: "El campo {field} de un {kind} debe ser texto",
      hint: "Envíalo como cadena de texto, por ejemplo https://central.example.com.",
    },
    item_conflict: {
      text: "El {kind} {name} ya existe en este servidor y no es de la flota",
      hint: "Aplica de nuevo y elige sustituirlo, o ponle otro nombre al ajuste de la flota.",
    },
    item_refused: {
      text: "Este servidor no aceptó el {kind} {name} de la flota, y no lo aceptará mientras el valor sea el mismo",
      hint: "Lo que respondió está junto al ajuste. Cambia el valor de la flota, o lo que el servidor no acepta, y aplica de nuevo.",
    },
    item_unsupported: {
      text: "Este servidor no puede recibir un {kind} de la flota: no ofrece {operation}",
      hint: "Tiene un Noust más antiguo: actualízalo primero.",
    },
    kind_not_yet: {
      text: "La central todavía no puede gestionar {kind} para la flota",
      hint: "Por ahora, fíjalo en cada servidor, en sus propios ajustes.",
    },
    managed_missing: {
      text: "Este servidor no tiene ningún {kind} llamado {name}",
      hint: "Un ajuste se anota como de la flota cuando la central lo ha escrito: escríbelo primero.",
    },
    missing_field: {
      text: "Un {kind} necesita {field}",
      hint: "Un servidor no puede crearlo sin eso.",
    },
    no_such_setting: {
      text: "La flota no tiene ningún {kind} llamado {name}",
      hint: "Mira lo que tiene con: GET /api/fleet/settings",
    },
    not_managed: {
      text: "Ninguna central gestiona el {kind} {name} en este servidor",
      hint: "Solo se puede pedir que vuelva un ajuste que una central haya empujado.",
    },
    out_of_reach: {
      domain: {
        text: "La ruta del {kind} {name} nombra dominios que ninguna aplicación de este servidor tiene, así que no se envía aquí",
        hint: "Se envía aquí en cuanto una aplicación de este servidor tenga un dominio que la ruta nombra: aplica de nuevo tras desplegarla.",
      },
      server: {
        text: "La ruta del {kind} {name} no nombra este servidor, así que no se envía aquí",
        hint: "Añade este servidor a los servidores de la ruta, o quita la lista, para enviarlo aquí.",
      },
      tag: {
        text: "La ruta del {kind} {name} nombra etiquetas que ninguna aplicación de este servidor lleva, así que no se envía aquí",
        hint: "Se envía aquí en cuanto una aplicación de este servidor lleve una etiqueta que la ruta nombra (junto con un dominio que nombre, si la ruta tiene los dos): aplica de nuevo tras etiquetarla.",
      },
    },
    permission_missing: {
      text: "Fijar un {kind} para la flota necesita el permiso {permission}",
      hint: "Es el permiso que pide fijarlo en un solo servidor: pide a un administrador un rol que lo tenga.",
    },
    reach_unknown: {
      text: "No se pudieron leer las aplicaciones de este servidor, así que no se sabe si el {kind} {name} puede coincidir con algo en él",
      hint: "No se envió nada. Aplica de nuevo cuando el servidor responda sus aplicaciones.",
    },
    route_invalid: {
      text: "La ruta de este canal no es válida: {problem}",
      hint: "Una ruta de flota admite apps (dominios, con * y ?), tags, min_severity, server_events y servers (nombres y patrones de los servidores de esta central).",
    },
    route_local: {
      text: "Un canal de la flota no se puede enrutar por {list}",
      hint: "Los proyectos y los entornos son de cada servidor. Enruta por dominio, etiqueta, gravedad, evento o servidor, o crea un canal de equipo en el servidor que tiene el proyecto.",
    },
    secret_missing: {
      text: "{field} está oculto y todavía no hay nada guardado",
      hint: "Escribe el secreto otra vez: solo se muestra como {redacted} cuando hay uno guardado.",
    },
    single_name: {
      text: "Solo hay un {kind} para la flota y se llama {name}",
      hint: "Fíjalo como {name}.",
    },
    sync_ceiling: {
      text: "Este servidor deja a su central hacer como mucho '{level}', y aplicar los ajustes de la flota necesita 'admin'",
      hint: "Súbelo en este servidor, como root:\n  {command}",
    },
    sync_required: {
      text: "Solo la central que gestiona este servidor puede anotar un ajuste como de la flota",
      hint: "La central lo hace cuando aplica un ajuste; nadie lo anota a mano.",
    },
    sync_route: {
      text: "Un empuje de los ajustes de la flota no puede hacer {method} {path}",
      hint: "Solo puede escribir los ajustes que gestiona la flota: canales, reglas de alerta, destinos de copia, accesos a registros, variables compartidas y la dirección de la consola de la central.",
    },
    unknown_field: {
      text: "Un {kind} no tiene ningún campo llamado {field}",
      hint: "Un {kind} admite: {fields}.",
    },
    unknown_kind: {
      text: "{kind} no es algo que gestione la flota",
      hint: "La flota gestiona: {kinds}.",
    },
    unknown_node: {
      text: "No hay ningún servidor llamado {node} en esta flota",
      hint: "Lista los servidores con: {command}",
    },
    value_not_object: {
      text: "El valor de un {kind} debe ser un objeto de campos",
      hint: "Envía los campos que los ajustes de un servidor admiten para un {kind}.",
    },
    value_too_large: {
      text: "Este {kind} es mayor que los {limit} bytes que puede ocupar un ajuste",
    },
  },
  host: {
    updates_unsupported: {
      no_manager: {
        text: "Noust maneja apt, dnf y zypper, y aquí no hay ninguno instalado. Actualiza este sistema con su propio gestor de paquetes.",
      },
      transactional: {
        text: "Este sistema instala los paquetes mediante transacciones y un reinicio (transactional-update o un sistema basado en imágenes), así que Noust solo informa de su estado. Actualízalo con su propia herramienta.",
      },
    },
  },
  how_it_runs: {
    container: {
      no_build: {
        text: "Todavía no puede ir en un contenedor: el repositorio no tiene Dockerfile y Railpack no está instalado en este servidor.",
        hint: "Añade un Dockerfile al repositorio o instala Railpack en este servidor ({command}), que construye sin él.",
      },
      no_build_here: {
        text: "Aquí no puede ir en un contenedor: el repositorio no tiene Dockerfile y lo que construye un contenedor sin él no está disponible en esta máquina.",
        hint: "Añade un Dockerfile al repositorio, o despliega una imagen de un registro o un archivo Compose.",
      },
    },
    server: {
      nothing_recognised: {
        text: "Nada de lo que hay en el repositorio se ejecuta directamente en el servidor: Noust no reconoce en él un programa propio.",
      },
    },
    why: {
      compose: {
        text: "Un Compose siempre corre en contenedores: es su forma.",
      },
      container_dockerfile: {
        text: "Noust propone un contenedor: el repositorio trae su Dockerfile, que dice cómo se construye y se arranca. También se puede construir y arrancar directamente en el servidor ({type}).",
      },
      container_machine: {
        text: "Noust propone un contenedor: este servidor no puede ejecutarla directamente.",
      },
      container_only: {
        text: "Noust propone un contenedor: el repositorio trae su Dockerfile, que dice cómo se construye y se arranca, y nada de lo que hay en él se ejecuta directamente en el servidor.",
      },
      container_railpack: {
        text: "Noust propone un contenedor, construido con Railpack: nada de lo que hay en el repositorio se ejecuta directamente en el servidor.",
      },
      docker_only: {
        text: "Esta máquina solo ejecuta aplicaciones en contenedores.",
      },
      none: {
        text: "Ahora mismo no es posible ninguna de las dos formas en esta máquina; abajo se dice qué lo impide.",
      },
      nothing_runs_here: {
        text: "Nada de lo que hay en este repositorio se ejecuta en esta máquina: solo despliega contenedores, y el repositorio no tiene un Dockerfile ni un archivo Compose con que hacer uno.",
        hint: "Añade un Dockerfile o un archivo Compose al repositorio y vuelve a desplegarlo, o despliega una imagen de un registro.",
      },
      server_dockerfile: {
        text: "Noust propone ejecutarla directamente en el servidor: es un proyecto {type} y arranca con su propio comando. Tiene un Dockerfile, así que también puede ir en un contenedor.",
      },
      server_only: {
        text: "Noust propone ejecutarla directamente en el servidor: es un proyecto {type} y arranca con su propio comando.",
      },
      server_railpack: {
        text: "Noust propone ejecutarla directamente en el servidor: es un proyecto {type} y arranca con su propio comando. Railpack está instalado aquí, así que también puede ir en un contenedor, construida sin Dockerfile.",
      },
    },
  },
  inspect: {
    can_deploy: {
      text: "Noust puede desplegar esto como {type}.",
    },
    can_deploy_also: {
      text: "Noust puede desplegar esto como {type}. También se parece a {others}; elige ese tipo en su lugar para desplegarlo así.",
    },
    container_dockerfile: {
      text: "Noust puede desplegar esto como un contenedor, construido con su Dockerfile.",
    },
    container_dockerfile_also: {
      text: "Noust puede desplegar esto como un contenedor, construido con su Dockerfile. También se parece a {others}; elige ese tipo en su lugar para desplegarlo así.",
    },
    container_railpack: {
      text: "Noust puede desplegar esto como un contenedor, construido con Railpack: no tiene Dockerfile.",
    },
    container_railpack_also: {
      text: "Noust puede desplegar esto como un contenedor, construido con Railpack: no tiene Dockerfile. También se parece a {others}; elige ese tipo en su lugar para desplegarlo así.",
    },
    dockerfile: {
      unreadable: {
        text: "El repositorio tiene un {dockerfile}, pero no se pudo leer como tal.",
        hint: "Despliégalo como contenedor: {command}. Comprueba que el {dockerfile} es un archivo, no un enlace, y que está confirmado en esta rama.",
      },
    },
    dotnet: {
      no_web_project: {
        text: "Es un proyecto .NET ({marker}), pero Noust no encontró ningún proyecto web que ejecutar en él.",
        hint: "Despliégalo como contenedor: añade un Dockerfile al repositorio y despliégalo con --type container. Sin Dockerfile, instala Railpack ({setup_command}), que lo construye como contenedor por sí solo: --type container --builder railpack.",
      },
      no_web_project_with_railpack: {
        text: "Es un proyecto .NET ({marker}), pero Noust no encontró ningún proyecto web que ejecutar en él.",
        hint: "Despliégalo como contenedor, que Railpack construye sin Dockerfile (está instalado aquí): {command}. O añade un Dockerfile y despliégalo con --type container.",
      },
    },
    install_deno: {
      text: "Instala Deno 2 para todo el sistema, donde la cuenta de compilación pueda ejecutarlo ({command}, o el instalador de {url} con {env_command}). Después despliégalo.",
    },
    install_setup_init: {
      text: "Instala lo que necesita con {command} y después despliégalo.",
    },
    install_toolchain: {
      text: "Instala las herramientas con: {command}. Después despliégalo.",
    },
    missing_programs: {
      text: "Es un proyecto {type}, pero este servidor no tiene {programs}.",
    },
    no_match: {
      text: "Nada del repositorio coincide con un tipo de aplicación que Noust despliegue.",
      hint: "Noust reconoce un proyecto por los archivos de la raíz del repositorio ({examples}, o un package.json con un script start). Revisa la rama, o elige un tipo explícitamente en vez de fiarte de la detección automática.",
    },
    package_json: {
      no_start: {
        text: "package.json no tiene un script start, ni una entrada main, ni ningún framework que Noust reconozca (Next.js, Vite, Nuxt, SvelteKit, Astro, Remix, Angular).",
        hint: "Añade un script start a package.json ({example_command}) o una entrada \"main\", para que Noust sepa cómo ejecutarlo; o elige el tipo explícitamente.",
      },
      unreadable: {
        text: "package.json no se puede leer como JSON.",
        hint: "Arregla package.json y vuelve a inspeccionar ({error}).",
      },
    },
    stack: {
      no_deployer: {
        text: "Es un proyecto {stack} ({marker}) y Noust no sabe desplegar proyectos {stack} por sí solo.",
        hint: "Despliégalo como contenedor: añade un Dockerfile al repositorio y despliégalo con --type container. Sin Dockerfile, instala Railpack ({setup_command}), que lo construye como contenedor por sí solo: --type container --builder railpack.",
      },
      no_deployer_with_railpack: {
        text: "Es un proyecto {stack} ({marker}) y Noust no sabe desplegar proyectos {stack} por sí solo.",
        hint: "Despliégalo como contenedor, que Railpack construye sin Dockerfile (está instalado aquí): {command}. O añade un Dockerfile y despliégalo con --type container.",
      },
      no_program: {
        text: "Es un proyecto {stack} ({marker}), pero Noust no encontró ningún programa que ejecutar en él.",
        hint: "Despliégalo como contenedor: añade un Dockerfile al repositorio y despliégalo con --type container. Sin Dockerfile, instala Railpack ({setup_command}), que lo construye como contenedor por sí solo: --type container --builder railpack.",
      },
      no_program_with_railpack: {
        text: "Es un proyecto {stack} ({marker}), pero Noust no encontró ningún programa que ejecutar en él.",
        hint: "Despliégalo como contenedor, que Railpack construye sin Dockerfile (está instalado aquí): {command}. O añade un Dockerfile y despliégalo con --type container.",
      },
    },
    subprojects: {
      text: "En la raíz del repositorio no hay nada que Noust despliegue; se encontró {found}.",
      hint: "Noust despliega un repositorio desde su raíz, o una aplicación por proyecto: un monorepo de JavaScript (workspaces de npm, Yarn, pnpm, Lerna, Nx o Turborepo) se lee con '{detect_command}' y cada aplicación se crea con '{create_command}', con versiones y vigilando solo sus propios archivos. Si no, despliega cada proyecto desde un repositorio propio, o añade en la raíz un compose.yaml que los construya y despliégalo como Docker Compose.",
    },
    turbo: {
      no_apps: {
        text: "El repositorio usa Turborepo (turbo.json), pero no es un monorepo que Noust despliegue: ninguna app de apps/ tiene un package.json.",
        hint: "El tipo monorepo necesita turbo.json, una configuración de workspace y al menos dos apps en apps/, cada una con su propio package.json. Con una sola app, llévala a la raíz del repositorio; o añade en la raíz un compose.yaml que construya las apps y despliégalo como Docker Compose.",
      },
      no_workspace: {
        text: "El repositorio usa Turborepo (turbo.json), pero no es un monorepo que Noust despliegue: no hay workspace (pnpm-workspace.yaml, o \"workspaces\" en package.json).",
        hint: "El tipo monorepo necesita turbo.json, una configuración de workspace y al menos dos apps en apps/, cada una con su propio package.json. Con una sola app, llévala a la raíz del repositorio; o añade en la raíz un compose.yaml que construya las apps y despliégalo como Docker Compose.",
      },
      no_workspace_no_apps: {
        text: "El repositorio usa Turborepo (turbo.json), pero no es un monorepo que Noust despliegue: no hay workspace (pnpm-workspace.yaml, o \"workspaces\" en package.json); ninguna app de apps/ tiene un package.json.",
        hint: "El tipo monorepo necesita turbo.json, una configuración de workspace y al menos dos apps en apps/, cada una con su propio package.json. Con una sola app, llévala a la raíz del repositorio; o añade en la raíz un compose.yaml que construya las apps y despliégalo como Docker Compose.",
      },
      no_workspace_one_app: {
        text: "El repositorio usa Turborepo (turbo.json), pero no es un monorepo que Noust despliegue: no hay workspace (pnpm-workspace.yaml, o \"workspaces\" en package.json); solo apps/{app}/ tiene un package.json en apps/.",
        hint: "El tipo monorepo necesita turbo.json, una configuración de workspace y al menos dos apps en apps/, cada una con su propio package.json. Con una sola app, llévala a la raíz del repositorio; o añade en la raíz un compose.yaml que construya las apps y despliégalo como Docker Compose.",
      },
      one_app: {
        text: "El repositorio usa Turborepo (turbo.json), pero no es un monorepo que Noust despliegue: solo apps/{app}/ tiene un package.json en apps/.",
        hint: "El tipo monorepo necesita turbo.json, una configuración de workspace y al menos dos apps en apps/, cada una con su propio package.json. Con una sola app, llévala a la raíz del repositorio; o añade en la raíz un compose.yaml que construya las apps y despliégalo como Docker Compose.",
      },
      other: {
        text: "El repositorio usa Turborepo (turbo.json), pero no es un monorepo que Noust despliegue.",
        hint: "El tipo monorepo necesita turbo.json, una configuración de workspace y al menos dos apps en apps/, cada una con su propio package.json. Con una sola app, llévala a la raíz del repositorio; o añade en la raíz un compose.yaml que construya las apps y despliégalo como Docker Compose.",
      },
    },
  },
  invitation: {
    mail_failed: {
      text: "No se pudo enviar la invitación por correo: {reason}",
      hint: "La invitación existe: entrega su enlace tú mismo.",
    },
  },
  jobs: {
    step: {
      backup: {
        complete: {
          text: "Copia de seguridad completada",
        },
        creating: {
          text: "Creando la copia de seguridad",
        },
        upload_complete: {
          text: "Subida completada",
        },
        uploading: {
          text: "Subiendo a {destination}",
        },
      },
      bundle: {
        active: {
          text: "Versión activa",
        },
        building: {
          text: "Compilando para enviar",
        },
        packed: {
          text: "Empaquetada, a la espera de que la recojan",
        },
        receiving: {
          text: "Recibiendo la versión",
        },
      },
      certificate: {
        created: {
          text: "Certificado creado",
        },
        requesting: {
          text: "Pidiendo el certificado",
        },
        serving: {
          text: "Sirviéndolo",
        },
      },
      clone: {
        complete: {
          text: "Clonado completado",
        },
      },
      complete: {
        text: "Completado",
      },
      delete: {
        complete: {
          text: "Eliminación completada",
        },
      },
      deploy: {
        complete: {
          text: "Despliegue completado",
        },
        copying_data: {
          text: "Copiando los datos",
        },
        database: {
          text: "Creando la base de datos {engine}",
        },
        deploying: {
          text: "Desplegando la aplicación",
        },
        preparing: {
          text: "Preparando el despliegue",
        },
        recipe: {
          text: "Preparando la receta {recipe}",
        },
      },
      disk: {
        giving_limit: {
          text: "Pasando el límite al kernel",
        },
        measuring: {
          text: "Midiendo el directorio de la aplicación",
        },
        taking_limit: {
          text: "Quitando el límite al kernel",
        },
      },
      domains: {
        deleted: {
          text: "El certificado está eliminado",
        },
        deleting: {
          text: "Eliminando el certificado de {name}",
        },
        extended: {
          text: "El certificado cubre todos los dominios",
        },
        extending: {
          text: "Ampliando el certificado a todos los dominios",
        },
        giving_back: {
          text: "Devolviéndolo",
        },
        in_place: {
          text: "El certificado está en su sitio",
        },
        ordering: {
          text: "Pidiendo un certificado propio",
        },
        removed: {
          text: "El certificado cubre solo los dominios que quedan",
        },
        removing: {
          text: "Quitando el dominio del certificado",
        },
      },
      done: {
        text: "Todo hecho",
      },
      engine: {
        installing: {
          text: "Instalando {engine}",
        },
        uninstalling: {
          text: "Desinstalando {engine}",
        },
      },
      exec: {
        finished: {
          text: "Comando terminado",
        },
        running: {
          text: "Ejecutando un comando en {domain}",
        },
      },
      hardening: {
        changing: {
          text: "Cambiando el aislamiento de la unidad de la aplicación",
        },
      },
      identity: {
        moving: {
          text: "Pasando la aplicación a su propia cuenta",
        },
      },
      import: {
        complete: {
          text: "Importación completada",
        },
      },
      migrate: {
        complete: {
          text: "Migración completada",
        },
        moving: {
          text: "Pasando el árbol a versiones",
        },
        planning: {
          text: "Planificando la migración",
        },
      },
      packages: {
        installing: {
          text: "Instalando los paquetes del sistema",
        },
      },
      pitr: {
        recovering: {
          text: "Recuperación a un momento dado: {action}",
        },
      },
      promote: {
        complete: {
          text: "Promoción completada",
        },
      },
      renewal: {
        complete: {
          text: "Renovación completada",
        },
        none_due: {
          text: "Ningún certificado tocaba renovarse",
        },
        renewing: {
          text: "Renovando certificados",
        },
        unreadable: {
          text: "No se pudo leer la lista de certificados de certbot, así que no se sabe cuáles se renovaron",
        },
      },
      replicas: {
        starting: {
          text: "Arrancando las copias y preguntando a cada una si responde",
        },
      },
      restore: {
        complete: {
          text: "Restauración completada",
        },
        downloading: {
          text: "Descargando y restaurando la copia de seguridad",
        },
        restoring: {
          text: "Restaurando la copia de seguridad",
        },
      },
      rollback: {
        complete: {
          text: "Vuelta atrás completada",
        },
        rolling_back: {
          text: "Volviendo atrás",
        },
        to_deployment: {
          text: "Volviendo al despliegue {deployment}",
        },
      },
      sandbox: {
        building: {
          text: "Compilando el commit actual en el entorno aislado",
        },
      },
      staged: {
        building: {
          text: "Compilando sin activar",
        },
        built: {
          text: "Compilada, a la espera de promoverla",
        },
        promoted: {
          text: "Promovida",
        },
        promoting: {
          text: "Poniendo la versión en servicio",
        },
      },
      tuning: {
        tuning: {
          text: "Ajustando la unidad de la aplicación",
        },
      },
      update: {
        complete: {
          text: "Actualización completada",
        },
        unit_not_running: {
          text: "Se reinició, pero la unidad no está en marcha: mira sus registros",
        },
      },
      zero_downtime: {
        off: {
          text: "Desactivando las actualizaciones sin cortes",
        },
        on: {
          text: "Activando las actualizaciones sin cortes",
        },
      },
    },
    title: {
      app_exec: { text: "Ejecutar un comando en {domain}" },
      app_exec_any: { text: "Ejecutar un comando en una aplicación" },
      backup: { text: "Hacer una copia de {domain}" },
      backup_any: { text: "Hacer una copia de una aplicación" },
      backup_database: { text: "Hacer una copia de la base de datos {database}" },
      cert_acme_account: { text: "Registrar la cuenta ACME" },
      cert_create: { text: "Conseguir un certificado para {domain}" },
      cert_create_any: { text: "Conseguir un certificado" },
      cert_renew: { text: "Renovar el certificado de {domain}" },
      cert_renew_all: { text: "Renovar los certificados que toca renovar" },
      cleanup: { text: "Limpiar el servidor" },
      cloudflared_install: { text: "Instalar cloudflared" },
      custom: { text: "Hacer una tarea" },
      custom_of_app: { text: "Hacer una tarea para {domain}" },
      database: { text: "Hacer una tarea de bases de datos" },
      database_of_app: { text: "Trabajar en una base de datos de {domain}" },
      delete: { text: "Eliminar {domain}" },
      delete_any: { text: "Eliminar una aplicación" },
      deploy: { text: "Desplegar {domain}" },
      deploy_any: { text: "Desplegar una aplicación" },
      disk: { text: "Medir el disco que usa {domain}" },
      disk_any: { text: "Medir el disco que usa una aplicación" },
      disk_scan: { text: "Medir qué ocupa el disco" },
      fleet: { text: "Ejecutar una acción en toda la flota" },
      hardening: { text: "Cambiar el sandbox de {domain}" },
      hardening_any: { text: "Cambiar el sandbox de una aplicación" },
      identity_migrate: { text: "Dar a {domain} su propia cuenta de sistema" },
      identity_migrate_any: { text: "Dar a una aplicación su propia cuenta de sistema" },
      manifest: { text: "Aplicar un manifiesto" },
      migrate: { text: "Pasar {domain} a la disposición por releases" },
      migrate_any: { text: "Pasar una aplicación a la disposición por releases" },
      node_enroll: { text: "Añadir {node}" },
      node_enroll_any: { text: "Añadir un servidor" },
      node_provision: { text: "Crear el servidor {node}" },
      node_provision_any: { text: "Crear un servidor" },
      os_refresh: { text: "Actualizar las listas de paquetes" },
      os_update: { text: "Actualizar el sistema" },
      push: { text: "Enviar una copia a {destination}" },
      push_any: { text: "Enviar una copia a su destino" },
      replicas: { text: "Cambiar las copias en marcha de {domain}" },
      replicas_any: { text: "Cambiar las copias en marcha de una aplicación" },
      restore: { text: "Restaurar una copia en {domain}" },
      restore_any: { text: "Restaurar una copia" },
      rollback: { text: "Volver atrás en {domain}" },
      rollback_any: { text: "Volver atrás en una aplicación" },
      sandbox_test: { text: "Probar {domain} en el sandbox de compilación" },
      sandbox_test_any: { text: "Probar una aplicación en el sandbox de compilación" },
      self_update: { text: "Actualizar Noust" },
      server_action: { text: "Hacer una tarea del servidor" },
      server_action_dns_install: { text: "Instalar Knot DNS" },
      server_action_dns_setup: { text: "Configurar Noust DNS como {role}" },
      server_action_software_install: { text: "Instalar {component}" },
      server_action_software_remove: { text: "Quitar {component}" },
      server_security: { text: "Hacer una tarea de seguridad" },
      service_action: { text: "Reiniciar servicios" },
      site_action: { text: "Cambiar un sitio" },
      site_console_expose: { text: "Publicar la consola en {domain}" },
      site_console_unexpose: { text: "Dejar de publicar la consola" },
      site_status_page_publish: { text: "Publicar la página de estado en {domain}" },
      site_status_page_unpublish: { text: "Dejar de publicar la página de estado" },
      site_webserver_move: { text: "Pasar los sitios a {webserver}" },
      swap: { text: "Cambiar el archivo de intercambio" },
      swap_create: { text: "Crear un archivo de intercambio" },
      swap_remove: { text: "Quitar el archivo de intercambio" },
      tuning: { text: "Ajustar {domain}" },
      tuning_any: { text: "Ajustar una aplicación" },
      update: { text: "Actualizar {domain}" },
      update_any: { text: "Actualizar una aplicación" },
      zero_downtime: { text: "Cambiar la activación sin cortes de {domain}" },
      zero_downtime_any: { text: "Cambiar la activación sin cortes" },
    },
  },
  mail: {
    no_public_url: {
      text: "La consola no tiene una dirección pública que poner en el enlace",
      hint: "Define web.public_url con la dirección en la que las personas abren la consola.",
    },
    no_transport: {
      text: "Este servidor no tiene ninguna forma de enviar correo",
      hint: "Configura una cuenta de correo o un servicio de correo en Ajustes > Canales de aviso y vuelve a pedirlo.",
    },
  },
  names: {
    app_exists: {
      text: "Ya hay una aplicación en {domain}",
    },
    being_deployed: {
      text: "Se está desplegando una aplicación que en el servidor se llama {name}",
      hint: "Espera a que termine ese despliegue y vuelve a intentarlo.",
    },
    same_on_server: {
      text: "{domain} se llamaría {name} en el servidor, igual que una aplicación, un sitio o un servicio que ya existe",
      hint: "La carpeta, el servicio, las copias y los ficheros del servidor web se llaman como el dominio, con guiones en vez de puntos. Usa otro dominio o añade este a esa aplicación como alias.",
    },
    unavailable: {
      text: "El nombre {name} no está disponible",
      hint: "Elige un nombre que cuelgue de una de tus aplicaciones o que no tenga nadie. Quien administra este servidor puede dar cualquier nombre.",
    },
    unit_taken: {
      text: "{unit} ya es una unidad de otra aplicación de este servidor",
      hint: "Cada unidad se llama como la aplicación y el proceso, y dos aplicaciones no pueden tener la misma. Ponle otro nombre al proceso o al espacio de trabajo.",
    },
    unit_reserved: {
      text: "El nombre {unit} no está libre para una aplicación",
      hint: "Es el de una unidad de Noust o del sistema, esté instalada aquí o no. Crea la aplicación con otro nombre.",
    },
    rule: {
      dashes: {
        text: "Usa letras minúsculas, dígitos y guiones sueltos, empezando por una letra, con un máximo de {max} caracteres.",
      },
      underscores: {
        text: "Usa letras minúsculas, dígitos y guiones bajos sueltos, empezando por una letra, con un máximo de {max} caracteres.",
      },
      words: {
        text: "Usa letras minúsculas, dígitos, '-' y '_', empezando por una letra, con un máximo de {max} caracteres.",
      },
    },
  },
  monitor: {
    observation: {
      name_pattern: {
        text: "El nombre del ejecutable empieza por «{prefix}», un nombre que usan programas maliciosos conocidos de minería de criptomonedas y botnets. Es un aviso, no un veredicto: identifica el binario antes de actuar.",
      },
      resource_usage: {
        text: "Uso sostenido de recursos: CPU al {cpu} % (umbral {cpu_threshold} %), memoria al {memory} % (umbral {memory_threshold} %).",
      },
    },
  },
  networks: {
    finding: {
      default_bridge: {
        text: "Es el puente por defecto de Docker: todo contenedor que se arranca sin una red está en él, y se alcanzan entre sí por la dirección.",
      },
      host: {
        text: "Es la red propia del anfitrión: los contenedores no tienen una red propia.",
      },
      internal: {
        text: "Es interna: los contenedores que están en ella no pueden salir al exterior.",
      },
      made_elsewhere: {
        text: "No la creó Compose: se hizo a mano o con otra herramienta.",
      },
      owned_by_another: {
        text: "Pertenece a la pila {owner}, que la creó.",
      },
      shared_many: {
        text: "Está compartida: {members} y {more} más también están en ella.",
      },
      shared_one: {
        text: "Está compartida: {members} también está en ella.",
      },
      shared_several: {
        text: "Está compartida: {members} también están en ella.",
      },
    },
    not_applicable: {
      text: "Esta aplicación no se ejecuta en Docker, así que no tiene red de Docker.",
    },
  },
  operations: {
    app_apply: { text: "Aplicar una declaración a {target}" },
    app_move: { text: "Mover {target} a otro proyecto" },
    app_restart: { text: "Reiniciar {target}" },
    app_start: { text: "Iniciar {target}" },
    app_stop: { text: "Detener {target}" },
    backup_verify: { text: "Verificar la copia {target}" },
    build_apply: { text: "Aplicar los ajustes de compilación de {target}" },
    build_cache_clear: { text: "Vaciar la caché de compilación de {target}" },
    compose_import: { text: "Importar un proyecto de Compose" },
    cron_run: { text: "Ejecutar la tarea programada {target}" },
    encryption_enable: { text: "Activar el cifrado de las copias" },
    encryption_rotate: { text: "Rotar la clave de cifrado de las copias" },
    engine_restart: { text: "Reiniciar el motor de bases de datos {target}" },
    engine_start: { text: "Iniciar el motor de bases de datos {target}" },
    engine_stop: { text: "Detener el motor de bases de datos {target}" },
    env_sync: { text: "Sincronizar el entorno de {target}" },
    fleet_settings_apply: { text: "Aplicar los ajustes de la flota" },
    monitor_install: { text: "Instalar el monitor" },
    monitor_scan: { text: "Analizar el servidor con el monitor" },
    node_test: { text: "Probar la conexión con {target}" },
    power_reboot: { text: "Reiniciar el servidor" },
    power_shutdown: { text: "Apagar el servidor" },
    probe_check: { text: "Comprobar la sonda {target}" },
    service_restart: { text: "Reiniciar el servicio {target}" },
    service_start: { text: "Iniciar el servicio {target}" },
    service_stop: { text: "Detener el servicio {target}" },
    sites_reload: { text: "Recargar los sitios del servidor web" },
    waf_install: { text: "Instalar el cortafuegos de aplicaciones web" },
  },
  plans: {
    credential_busy: {
      text: "Ya tienes {limit} simulaciones en marcha",
      hint: "Espera a que acabe una y vuelve a pedirlo.",
    },
    blocked: {
      refused: {
        text: "Lo rechazaría: {reason}",
        hint: "{fix}",
      },
      refused_plain: {
        text: "Lo rechazaría: {reason}",
      },
      nothing_new: {
        text: "{branch} no tiene nada nuevo desde {live}, que es lo que está en marcha",
        hint: "Actualizar con «forzar» vuelve a compilar la misma versión, lo que tiene sentido si cambió el entorno o las dependencias, o si la última compilación falló.",
      },
      busy: {
        text: "{operation} se está ejecutando en {domain} desde {since}",
        hint: "Espera a que acabe, o míralo en las tareas, y vuelve a preguntar.",
      },
    },
    confirm: {
      frozen: {
        text: "Los despliegues de {domain} están congelados hasta {until}: {reason}",
      },
      frozen_open: {
        text: "Los despliegues de {domain} están congelados hasta que alguien lo levante: {reason}",
      },
      schema_changed: {
        text: "Volver a {target} de {domain} pasa por {count} despliegues que cambiaron el esquema de la base de datos: {deployments}",
        hint: "Noust devuelve el código, nunca la base de datos: el código antiguo funcionará con el esquema que dejaron esos despliegues. Restaura antes la base de datos desde una copia, o confirma que el código antiguo funciona con el esquema nuevo.",
      },
    },
    update: {
      release: {
        text: "Compila {domain} desde {branch} como una versión nueva y pasa a ella cuando responde a la comprobación de arranque. La versión que sirve ahora se queda en disco para volver a ella.",
      },
      in_place: {
        text: "Trae {branch} al directorio desde el que corre {domain}, lo compila ahí y lo reinicia tras la comprobación de arranque. Lo que estaba compilado se sustituye por la compilación nueva.",
      },
      exact: {
        text: "Despliega {what} de {domain} y pasa a ello cuando responde a la comprobación de arranque.",
      },
      containers: {
        text: "Vuelve a descargar las imágenes de {domain} y recrea los contenedores que cambiaron, con una comprobación de arranque tras otra.",
      },
    },
    rollback: {
      instant: {
        text: "Vuelve {domain} a la versión {release}, que ya está en disco, sin compilar nada. Si no responde a la comprobación de arranque, vuelve a servir la versión {previous}.",
      },
      rebuild: {
        text: "Vuelve a compilar la versión {commit} de {domain} donde corre y la reinicia tras la comprobación de arranque.",
      },
      unavailable: {
        text: "Ahora no se puede volver al despliegue {deployment} de {domain}",
      },
      snapshot: {
        text: "Restaura los archivos de {domain} desde la copia {backup} tras hacer una copia de seguridad previa, la compila de nuevo y la reinicia tras la comprobación de arranque.",
      },
    },
    found: {
      upstream_new: {
        text: "{branch} ha avanzado: {domain} corre {live} y el repositorio está en {remote}",
      },
      database_stays: {
        text: "La base de datos no vuelve atrás: Noust devuelve el código y nunca los datos",
      },
      serving_now: {
        text: "Ahora sirve la versión {release}",
      },
      delete_files_kept: {
        text: "El directorio de {domain} se queda en disco: los archivos solo se eliminan si lo pides",
      },
      delete_certificate_kept: {
        text: "El certificado de {domain} se queda: solo se elimina si lo pides",
      },
      delete_volumes_kept: {
        text: "Los volúmenes de Docker de {domain} se quedan, con sus datos: solo se eliminan si lo pides",
      },
      delete_database_kept: {
        text: "La base de datos {database} se queda: una base de datos solo se elimina si lo pides, y nunca si la usa otra aplicación",
      },
      delete_database_dropped: {
        text: "La base de datos {database} se elimina tras una última copia",
      },
      migrate_persistent: {
        text: "{count} rutas pasan al directorio compartido y se quedan allí",
      },
      migrate_untracked: {
        text: "{count} archivos que git no sigue se quedan solo en la primera versión",
      },
      migrate_warning: {
        text: "{warning}",
      },
    },
    unknown: {
      build: {
        text: "Qué órdenes de instalación y compilación se ejecutan, si pasan y cuánto tardan: salen de los archivos y guiones del propio repositorio, que un plan no descarga ni ejecuta",
      },
      new_code: {
        text: "Qué cambia el código nuevo: si pide variables nuevas, ejecuta una migración o altera el esquema de la base de datos está en código que aún no se ha descargado",
      },
      health: {
        text: "Si la versión nueva responde a la comprobación de arranque ({check}): todavía no existe. Si no responde, vuelve la versión que sirve ahora",
      },
      health_older: {
        text: "Si la versión anterior sigue respondiendo a la comprobación de arranque ({check}) con lo que la aplicación guarda ahora. Si no responde, vuelve la versión que sirve ahora",
      },
      rebuild: {
        text: "Si volver a compilar la versión {commit} funciona: es el guion del propio repositorio, y un plan no lo ejecuta",
      },
      readback: {
        text: "Un plan no guarda lo que la operación va anotando por el camino, así que un paso que lo vuelve a leer (un sitio que lista un nombre recién añadido) se enseña como está ahora",
      },
      stopped: {
        text: "El plan acaba aquí: lo que sigue depende de lo que habrían producido los pasos anteriores. La operación dijo: {reason}",
      },
      remote: {
        text: "Qué versiones entrarían: no se pudo preguntar al repositorio a tiempo ({reason})",
      },
      health_limits: {
        text: "Si la aplicación responde a la comprobación de arranque ({check}) con los límites nuevos. Si no responde, vuelven los límites de antes",
      },
      authority: {
        text: "Si la autoridad de certificación acepta la renovación de {domain}: comprueba desde internet que el nombre apunta a este servidor, y un plan no se lo pregunta",
      },
      dns: {
        text: "Si {name} apunta a este servidor: eso lo dice el DNS, y la autoridad de certificación lo necesita",
      },
      service_health: {
        text: "Si {domain} responde cuando ya corre: nada lo comprueba después, como sí hace una actualización",
      },
      docker_owner: {
        text: "Si algo ajeno a Noust espera lo que se elimina: Noust juzga de quién es cada cosa, no quién la necesita",
      },
      migrate_steps: {
        text: "Las órdenes del traslado no se simulan una a una: un ensayo dice qué movería y qué reescribiría, y la comprobación de arranque con la estructura nueva es lo único que no puede preguntar",
      },
      probes_skipped: {
        text: "No se hicieron {count} consultas al servidor porque el plan se quedó sin tiempo: lo que depende de ellas puede ser distinto",
      },
    },
    limits: {
      restart: {
        text: "Da a {domain} estos límites (memoria {memory}, CPU {cpu}, tareas {tasks}) reescribiendo su unidad y reiniciándolo tras la comprobación de arranque. Si no responde con ellos, vuelven los límites de antes.",
      },
      no_restart: {
        text: "Da a {domain} estos límites (memoria {memory}, CPU {cpu}, tareas {tasks}) reescribiendo su unidad. Los procesos que corren ahora conservan los límites con los que arrancaron hasta que se reinicie.",
      },
    },
    cert: {
      renew: {
        text: "Pide a la autoridad de certificación que renueve el certificado de {domain} con certbot, que solo lo hace si está cerca de caducar, y recarga el servidor web cuando se renueva.",
      },
      renew_forced: {
        text: "Pide a la autoridad de certificación que renueve el certificado de {domain} con certbot aunque no esté cerca de caducar, y recarga el servidor web cuando se renueva.",
      },
    },
    domain: {
      add: {
        text: "Hace que {domain} responda también en {name}: anota el nombre, reescribe el sitio y recarga el servidor web. Si el sitio sirve TLS, ampliar el certificado es otra tarea aparte.",
      },
      remove: {
        text: "Hace que {domain} deje de responder en {name}: reescribe el sitio y recarga el servidor web. El certificado se deja como está y no se revoca nada.",
      },
    },
    delete: {
      app: {
        text: "Borra {domain}: su servicio, su sitio y su registro desaparecen.",
      },
    },
    service: {
      restart: {
        text: "Reinicia {domain}: su servicio se para y vuelve a arrancar, así que puede no responder unos segundos.",
      },
      stop: {
        text: "Para {domain}: no responde hasta que alguien lo arranque otra vez. Sus archivos y sus datos se quedan.",
      },
      start: {
        text: "Arranca el servicio de {domain}.",
      },
    },
    docker: {
      cleanup: {
        text: "Elimina las {count} cosas que se eligieron en el plan de la limpieza, cada una a través de la puerta que vuelve a juzgar de quién es. No toca nada más.",
      },
    },
    outside: {
      dns_create: {
        text: "Crearía el registro {type} {name} -> {content} en la zona {zone} de su proveedor de DNS",
      },
      dns_update: {
        text: "Haría que el registro {type} {name} apunte a {content} en la zona {zone} de su proveedor de DNS",
      },
      dns_delete: {
        text: "Eliminaría el registro {type} {name} de la zona {zone} de su proveedor de DNS",
      },
      request: {
        text: "Enviaría una petición {method} a {host}",
      },
      notify: {
        text: "Enviaría un aviso por el canal {channel} ({kind})",
      },
      cloud_create: {
        text: "Crearía el servidor {name} en {provider}",
      },
      cloud_delete: {
        text: "Eliminaría el servidor {server} de {provider}",
      },
    },
    migrate: {
      app: {
        text: "Pasa {domain} a versiones: la unidad se para mientras se mueve el árbol, la primera versión ({release}) se hace con lo que hay en disco y la aplicación tiene que responder a la comprobación de arranque con la estructura nueva, o todo vuelve a su sitio.",
      },
    },
  },
  power_checks: {
    jobs_running: { text: "En marcha ahora: {jobs}" },
    jobs_idle: { text: "No hay nada en marcha" },
    console_returns: { text: "La consola arranca con el servidor" },
    console_stays_down: {
      text: "La consola no es una unidad de systemd activada: no volverá a arrancar tras el reinicio. Ejecuta antes 'noust web enable'.",
    },
    apps_stay_down: { text: "Estas aplicaciones no están activadas y no volverán a arrancar: {apps}" },
    apps_return: { text: "Todas las aplicaciones arrancan con el servidor" },
    fstab_correct: { text: "fstab es correcto" },
    fstab_problem: {
      text: "findmnt --verify ha encontrado un problema, y un fstab erróneo puede dejar la máquina en modo de emergencia: {output}",
    },
    ramdisk_missing: { text: "El kernel más nuevo, {release}, no tiene disco RAM inicial en /boot" },
    ramdisk_present: { text: "El kernel más nuevo está completo" },
  },
  recipes: {
    root_equivalent: {
      agent: {
        text: "{title} es un agente de IA que ejecuta órdenes, y quien pueda manejarlo puede hacerle hacer todo lo que él puede: entrar en él es como entrar en una terminal",
        hint: "Su propia política de seguridad dice que no separa a unos usuarios de otros. Da su acceso solo a quien darías una terminal en este servidor, y no le pongas ninguna clave de modelo ni cuenta que no les darías a ellos.",
      },
      confirm_required: {
        text: "{title} tiene el poder de root en este servidor, y para instalarlo hace falta que lo confirmes",
        hint: "Si lo aceptas, confírmalo y vuelve a instalarlo: {command}",
      },
      docker_socket: {
        text: "{title} controla el Docker de este servidor, y eso equivale a tener root en él",
        hint: "Puede arrancar cualquier contenedor con cualquier parte del servidor montada, también las aplicaciones de Noust y sus datos. Instálalo solo si le darías root en el servidor a esta aplicación.",
      },
    },
    unavailable: {
      archived: {
        text: "El proyecto está archivado y ya no se mantiene",
        hint: "Usa la receta que lo sustituye, si el catálogo nombra una.",
      },
      host_ports: {
        text: "Necesita puertos que ya ocupan el servidor web y el correo del servidor",
        hint: "Ponlo en un servidor solo para él.",
      },
      licence: {
        text: "Su licencia no permite que alguien lo ponga en marcha para otros",
        hint: "Si tienes una licencia que lo permita, despliégalo desde su repositorio con 'noust create'.",
      },
      no_image: {
        text: "El proyecto no publica ninguna imagen de contenedor que se pueda fijar",
        hint: "Despliégalo desde el repositorio del proyecto con 'noust create', o añade un Dockerfile propio.",
      },
      no_sign_in: {
        text: "Su interfaz web no tiene inicio de sesión propio y guarda las claves con las que trabaja",
        hint: "Entra por un túnel SSH al servidor, como explica su proyecto, nunca por una dirección pública.",
      },
      not_an_application: {
        text: "Es un framework para construir aplicaciones, no una aplicación que instalar",
        hint: "Despliega tu propio proyecto desde su repositorio con 'noust create'.",
      },
      not_for_production: {
        text: "Su propio proyecto dice que esta edición no es para producción",
        hint: "Usa la edición que el proyecto mantiene para producción, desplegada desde su repositorio.",
      },
      platform_stack: {
        text: "Es una plataforma de decenas de servicios con su propio proxy",
        hint: "Ponla en un servidor solo para ella, con el instalador del proyecto.",
      },
      root_equivalent: {
        text: "Controla el Docker del servidor, y eso equivale a ser root en él",
        hint: "Despliégalo tú con 'noust create' si lo aceptas, en un servidor que sea tuyo.",
      },
    },
  },
  roles: {
    auditor_exclusive: {
      text: "{username} es auditor: revisa a todos y no tiene nada más",
      hint: "Usa otra cuenta para lo que deba poder hacer.",
    },
    in_use: {
      text: "El rol {name} sigue dado a {count} cuenta(s) o lugar(es)",
      hint: "Mira quién lo tiene con: {command}, quítaselo y después elimínalo.",
    },
    last_owner: {
      text: "{username} es la última cuenta que puede usar el rol de propietario",
      hint: "Un servidor siempre conserva a alguien que pueda hacerlo todo. Da primero el rol de propietario a otra cuenta que pueda entrar y este cambio podrá seguir.",
    },
    name_invalid: {
      text: "Nombre de rol no válido: {name}",
      hint: "Usa de 2 a 40 letras minúsculas, cifras o '-', empezando y acabando por letra o cifra, como 'release-manager'.",
    },
    name_system: {
      text: "{name} es el nombre de un rol integrado",
      hint: "Elige otro nombre. Los roles que trae Noust se pueden editar y devolver a como vienen, pero no redefinir con su nombre.",
    },
    name_taken: {
      text: "Ya existe un rol llamado {name}",
      hint: "Elige otro nombre, o mira ese con: {command}",
    },
    no_roles: {
      text: "Una cuenta necesita al menos un rol",
      hint: "Dale uno, como viewer.",
    },
    offer_unknown: {
      text: "{permission} no se ofrece al rol {name}",
      hint: "Mira lo que se ofrece con: {command}",
    },
    owner_by_owner: {
      text: "Solo un propietario puede dar o quitar el rol de propietario",
      hint: "Pídeselo a una cuenta que lo tenga. En el propio servidor puede hacerlo root: noust user roles.",
    },
    owner_protected: {
      text: "El rol de propietario no se puede cambiar ni eliminar",
      hint: "Tiene todos los permisos que existen, para que el servidor siempre conserve a alguien que pueda hacerlo todo. Para dar todo eso a una persona, dale el rol de propietario.",
    },
    owner_source: {
      text: "Un propietario inicia sesión con este proveedor y todavía no tiene segundo factor",
      hint: "Quien responde por el proveedor decide quién entra como él. Haz este cambio desde una cuenta de propietario, o pídele que active antes su segundo factor.",
    },
    permissions_many: {
      text: "Un rol tiene como máximo {max} permisos",
    },
    permissions_none: {
      text: "Un rol necesita al menos un permiso",
      hint: "Elige lo que puede hacer, como apps.read y apps.deploy.",
    },
    permissions_unknown: {
      text: "Permisos desconocidos: {names}",
      hint: "Lista todos los permisos que existen con: {command}",
    },
    reset_custom: {
      text: "{name} es un rol tuyo, así que no hay una versión de Noust a la que volver",
      hint: "Cámbialo, o elimínalo con: {command}",
    },
    seeded_kept: {
      text: "{name} viene con Noust, así que no se puede eliminar",
      hint: "Cambia lo que tiene, o devuélvelo a como viene con: {command}",
    },
    separation_account: {
      text: "{username} gobernaría el acceso y ejecutaría el servidor a la vez",
      hint: "Sus roles juntos tienen {governing} (quién puede ejecutar el servidor) con {running} (ejecutarlo). La separación de funciones las mantiene en manos distintas: da a la persona una segunda cuenta para la otra función.",
    },
    separation_role: {
      text: "{subject} gobernaría el acceso y ejecutaría el servidor a la vez",
      hint: "Tiene {governing} (quién puede ejecutar el servidor) junto con {running} (ejecutarlo). La separación de funciones las mantiene en manos distintas: divídelo en dos roles.",
    },
    too_many: {
      text: "Un servidor guarda como máximo {max} roles propios",
      hint: "Elimina uno que nadie tenga. Lístalos con: {command}",
    },
    unknown: {
      text: "No existe ningún rol llamado {name}",
      hint: "Lista los roles con: {command}",
    },
  },
  server: {
    descriptors_exhausted: {
      text: "Descriptores agotados: la consola no tiene ningún archivo más que abrir, así que falla lo que necesite uno",
      hint: "Reinicia la consola para liberarlos: {command}. Después ejecuta 'noust setup doctor': dice si su unidad aún tiene el límite de antes de la 4.3 (1024 archivos) y cómo escribir el nuevo.",
    },
  },
  sign_in_image: {
    alt_control: {
      text: "La descripción debe ser una sola línea de texto sin formato",
      hint: "Quita los saltos de línea y los caracteres de control.",
    },
    alt_too_long: {
      text: "La descripción tiene más de {limit} caracteres",
      hint: "Acórtala: un lector de pantalla la lee entera.",
    },
    animated: {
      text: "Una imagen animada no se admite como imagen del inicio de sesión",
      hint: "Usa una imagen fija: una animación no se puede pausar, y esta pantalla se lee.",
    },
    bad_fit: {
      text: "El ajuste debe ser cover o contain",
      hint: "Usa cover para rellenar el espacio (recortando lo que no quepa) o contain para mostrarla entera.",
    },
    damaged: {
      text: "El archivo {kind} está dañado o incompleto",
      hint: "Exporta la imagen otra vez y envía el archivo nuevo.",
    },
    no_image_yet: {
      text: "No hay una imagen del inicio de sesión a la que cambiar el ajuste o la descripción",
      hint: "Envía también la imagen.",
    },
    not_an_image: {
      text: "El archivo no es una imagen PNG, JPEG ni WebP",
      hint: "El tipo se lee del propio archivo, no de su nombre: exporta la imagen como PNG, JPEG o WebP.",
    },
    not_base64: {
      text: "La imagen debe enviarse como texto base64",
      hint: "Envía los bytes del archivo codificados en base64, sin prefijo data: y sin saltos de línea.",
    },
    svg_refused: {
      text: "Un SVG no se admite como imagen del inicio de sesión",
      hint: "Un SVG es código, y esta imagen la ve cualquiera que abra la consola antes de entrar. Expórtala como PNG, JPEG o WebP.",
    },
    too_large: {
      text: "La imagen pesa más de {limit}",
      hint: "Expórtala otra vez más pequeña o con más compresión y vuelve a enviarla.",
    },
    too_many_pixels: {
      text: "La imagen mide {width} por {height} píxeles, y el máximo es {limit} por cada lado",
      hint: "Redúcela y vuelve a enviarla.",
    },
    unsupported: {
      text: "Este archivo {kind} usa una codificación que no todos los navegadores dibujan",
      hint: "Guárdalo otra vez como imagen estándar, de 8 bits y no jerárquica, y vuelve a enviarlo.",
    },
  },
  sites: {
    name_does_not_fit: {
      text: "nginx no puede guardar el nombre {domain} en su tabla de nombres",
      hint: "Los cubos de esa tabla ({directive}) son demasiado pequeños para él. Noust los sube a {size} con {command}, que respeta un valor que alguien ya haya puesto: sube ese en su lugar. Un nombre de más de {longest} caracteres no cabe en {size}.",
    },
    config_updated: {
      text: "Configuración actualizada de {domain}. Recarga {webserver} para aplicarla.",
    },
    created: {
      not_loaded: {
        text: "Sitio creado: {domain}, pero {webserver} no lo cargó: {error}",
      },
      reload: {
        text: "Sitio creado: {domain}. Recarga {webserver} para servirlo.",
      },
      with_ssl: {
        text: "Sitio creado con SSL: {domain}.",
      },
      without_tls: {
        text: "Sitio creado: {domain}. Se pidió TLS, pero no se activó.",
      },
      without_tls_because: {
        text: "Sitio creado: {domain}. Se pidió TLS, pero no se activó: {error}.",
      },
    },
    deleted: {
      text: "Sitio eliminado: {domain}",
    },
    disabled: {
      text: "Sitio desactivado: {domain}",
    },
    enabled: {
      text: "Sitio activado: {domain}",
    },
    reloaded: {
      text: "{webserver} recargado",
    },
  },
  software: {
    apache: {
      purpose: {
        text: "Otro servidor web",
      },
    },
    auto_updates: {
      purpose: {
        text: "Instala solas las actualizaciones de seguridad",
      },
    },
    certbot: {
      purpose: {
        text: "Obtiene y renueva certificados HTTPS",
      },
    },
    chrony: {
      purpose: {
        text: "Mantiene el reloj en hora",
      },
    },
    cloudflared: {
      purpose: {
        text: "Conector de Cloudflare Tunnel",
      },
    },
    curl: {
      never: {
        text: "Noust descarga con él las claves y los instaladores que comprueba",
      },
      purpose: {
        text: "Descarga claves e instaladores",
      },
    },
    docker: {
      purpose: {
        text: "Ejecuta contenedores y aplicaciones Compose",
      },
    },
    fail2ban: {
      purpose: {
        text: "Bloquea direcciones que adivinan contraseñas",
      },
    },
    firewall: {
      never: {
        text: "Noust abre y cierra puertos con él, y es lo que mantiene cerrado el servidor",
      },
      purpose: {
        text: "Abre y cierra puertos",
      },
    },
    git: {
      never: {
        text: "Todo despliegue desde un repositorio lo necesita",
      },
      purpose: {
        text: "Descarga el código de las aplicaciones",
      },
    },
    gnupg: {
      never: {
        text: "Noust comprueba con él la clave de firma de cada repositorio que añade",
      },
      purpose: {
        text: "Comprueba las claves de los repositorios",
      },
    },
    hub: {
      text: "Esta central es un hub: no tiene software propio",
    },
    knot: {
      purpose: {
        text: "Servidor de nombres de las zonas DNS de Noust",
      },
    },
    mongodb: {
      purpose: {
        text: "Base de datos de documentos",
      },
    },
    mysql: {
      purpose: {
        text: "Motor de bases de datos MySQL o MariaDB",
      },
    },
    nginx: {
      purpose: {
        text: "Sirve las aplicaciones y termina el HTTPS",
      },
    },
    nginx_stream_module: {
      purpose: {
        text: "Publica puertos TCP y UDP",
      },
    },
    nodejs: {
      purpose: {
        text: "Ejecuta aplicaciones Node.js",
      },
    },
    noust: {
      never: {
        text: "Quitarlo sacaría a Noust, y la consola que estás usando, de este servidor",
      },
      purpose: {
        text: "Noust y sus bibliotecas",
      },
    },
    php: {
      purpose: {
        text: "Ejecuta aplicaciones PHP",
      },
    },
    postgresql: {
      purpose: {
        text: "Motor de bases de datos PostgreSQL",
      },
    },
    rclone: {
      purpose: {
        text: "Sube las copias a destinos remotos",
      },
    },
    redis: {
      purpose: {
        text: "Caché y almacén Redis o Valkey",
      },
    },
    sshd: {
      never: {
        text: "Quitarlo te dejaría sin acceso a esta máquina",
      },
      purpose: {
        text: "Cómo entras en esta máquina",
      },
    },
    systemd: {
      never: {
        text: "Todo lo de este servidor, Noust incluido, corre bajo él",
      },
      purpose: {
        text: "Ejecuta todos los servicios del servidor",
      },
    },
    waf: {
      purpose: {
        text: "Cortafuegos de aplicaciones web para sitios",
      },
    },
    refused: {
      cannot_tell: {
        text: "Noust no puede saber qué depende de {component}",
        hint: "{reason} Quitarlo sin saberlo podría romper lo que dependa de él.",
      },
      dependents: {
        text: "{component} no se puede quitar mientras algo dependa de él: {dependents}",
        hint: "Deja de usarlo primero (quita o mueve lo que sale en la lista) y luego quítalo.",
      },
      never: {
        text: "{component} no se quita nunca",
      },
      not_installed: {
        text: "{component} no está instalado",
      },
      takes_in_use: {
        text: "Quitar {component} quitaría también {other}, que está en uso: {dependents}",
        hint: "No se ha quitado nada. Deja de usar {other} primero.",
      },
      takes_never: {
        text: "Quitar {component} quitaría también {other}, que no se quita nunca",
        hint: "No se ha quitado nada.",
      },
      unknown_origin: {
        text: "Noust no instaló {component}",
        hint: "Otras cosas del sistema pueden usarlo. Repite la petición confirmándolo para quitarlo igualmente.",
      },
    },
  },
  sources: {
    central_only: {
      text: "Solo la central que gestiona este servidor puede cederle acceso a GitHub",
      hint: "La central hace y renueva la cesión por su cuenta; no hay nada que hacer en este servidor. Para clonar con una credencial propia de este servidor, dale a la aplicación una clave de despliegue.",
    },
    delivery_not_retryable: {
      text: "Ese evento está en estado {state}, y solo se puede entregar otra vez uno que se dio por perdido",
      hint: "Un servidor que ya tomó el evento no lo recibe dos veces; uno que aún espera lo vuelve a intentar solo.",
    },
    forward_gave_up: {
      text: "{node} no aceptó el {kind} de {repository} en {minutes} minutos, y la central lo dejó",
      hint: "No se desplegó nada en {node} por ello. Cuando vuelva a responder, actualiza allí la aplicación, o haz push otra vez.",
    },
    forward_refused: {
      text: "{node} no ha querido aceptar el {kind} de {repository}: {reason}",
      hint: "Las palabras del propio servidor van al lado. No se desplegó nada en {node} por ello.",
    },
    github_refused: {
      text: "GitHub no ha querido dar un token para la instalación {installation}",
      hint: "Las palabras de GitHub van al lado. Si la App se eliminó o cambiaron sus permisos, acepta los permisos nuevos en los ajustes de la App en GitHub, o instálala otra vez.",
    },
    lease_expired: {
      text: "El acceso a GitHub que {central} cedió a este servidor para {repository} terminó el {ended_at} y no se ha renovado",
      hint: "{central} llamó por última vez el {last_call} y no cedió uno nuevo: puede que no llegue a GitHub, o que su GitHub App ya no cubra {repository}. Hasta que lo haga, todo lo que arranque en este servidor y lea {repository} falla. Una clave de despliegue no depende de la central; mira: {command}",
    },
    lease_expired_quiet: {
      text: "El acceso a GitHub que {central} cedió a este servidor para {repository} terminó el {ended_at}, y {central} no ha llamado desde el {last_call}",
      hint: "Todo lo que arranque en este servidor y lea {repository} (una actualización programada, una preview) falla hasta que {central} vuelva a llamar y ceda uno nuevo: comprueba que la central está en marcha y llega a este servidor. Una clave de despliegue no depende de la central; mira: {command}",
    },
    no_app: {
      text: "Esta central no tiene una GitHub App con la que ceder acceso",
      hint: "Créala en la consola (Integraciones, GitHub) o con: noust github setup",
    },
    no_installation: {
      text: "Ninguna instalación de la GitHub App llega a {repository}",
      hint: "Instala la App en la cuenta {owner} y deja que lea {repository}: {url}",
    },
    node_ceiling: {
      text: "{node} deja a esta central solo leer, así que no se le puede ceder acceso a GitHub",
      hint: "Ceder acceso necesita el techo deploy o superior. En {node}, como root: {command}",
    },
    node_independent: {
      text: "{node} es independiente, así que esta central no le pasa nada de GitHub",
      hint: "Haz que vuelva a seguir la flota y le llegarán el acceso y los eventos de sus repositorios. Hasta entonces despliega con sus propias credenciales.",
    },
    node_refused: {
      text: "{node} no ha querido aceptar el acceso a GitHub: {reason}",
      hint: "Las palabras del propio servidor van al lado. Se intenta otra vez en unos minutos.",
    },
    node_unreachable: {
      text: "No se ha podido llegar a {node} para cederle acceso a GitHub",
      hint: "Se intenta otra vez en menos de un minuto, y el acceso que tiene termina solo. Compruébalo con: {command}",
    },
    node_unsupported: {
      text: "{node} ejecuta un Noust que no puede guardar el acceso a GitHub que esta central cede",
      hint: "Actualiza Noust en {node} a la 4.1 o posterior; el acceso se cede en menos de un minuto después.",
    },
    not_reachable: {
      text: "La GitHub App no puede leer {repository}",
      hint: "Añade {repository} a los repositorios a los que llega la instalación de la App: {url}",
    },
    webhook_unreachable: {
      text: "GitHub no llega a esta central, así que un push a un repositorio que sus servidores despliegan no despliega nada",
      hint: "Los servidores que gestiona no tienen una dirección a la que GitHub pueda llamar: el webhook de la App es de esta central. En un servidor con servidor web, dale un nombre propio: {command}. Detrás de un proxy tuyo, di dónde responde: {config_command}",
    },
  },
  storage: {
    effect: {
      docker_build_cache: {
        text: "Borra la caché de compilación de más de una semana. La próxima compilación será más lenta por ello.",
      },
      docker_dangling_images: {
        text: "Borra las imágenes que no tienen nombre ni contenedor. Las imágenes con nombre se conservan, igual que todas las noust_previous.",
      },
      docker_image: {
        text: "Borra la imagen {image}, sin --force: Docker se niega si un contenedor la usa.",
      },
      journal: {
        text: "Rota el diario y borra los archivos archivados que pasen del límite. El archivo activo no se toca.",
      },
      pkg_cache: {
        text: "Borra los archivos de paquetes descargados.",
      },
      releases: {
        text: "Borra las versiones que cada aplicación guarda por encima de su propio límite. La versión activa y a la que llevaría una vuelta atrás se conservan siempre.",
      },
    },
    run: {
      below_threshold: {
        text: "{mount} está al {percent}%, por debajo del {threshold}% que espera la política",
      },
      policy_off: {
        text: "la política de limpieza está desactivada",
      },
    },
    docker_image_rm_failed: {
      text: "'docker image rm {ref}' falló",
      hint: "No se cambió nada más. Debajo está la salida de la propia herramienta.",
    },
    docker_installed_system: {
      text: "Docker no está instalado en este sistema",
    },
    failed_exit_code: {
      text: "'{items}' falló (código de salida {exit_code})",
      hint: "No se cambió nada más. Debajo está la salida de la propia herramienta.",
    },
    give_size_age_both: {
      text: "Indica un tamaño o una antigüedad, no ambos",
      hint: "Usa size_mb o days.",
    },
    image_list_unused_images: {
      text: "Esa imagen no está en la lista de imágenes sin usar",
      hint: "Puede que la use un contenedor, o que ya no exista.",
    },
    image_list_unused_images_2: {
      text: "Esa imagen no está en la lista de imágenes sin usar: es una versión {value} a la que se puede volver",
      hint: "Noust nunca la ofrece para quitarla. Una aplicación conserva menos versiones con: noust releases keep",
    },
    name_image_id: {
      text: "Nombra la imagen por su id",
      hint: "Usa un id de la lista de imágenes sin usar.",
    },
    package_cache_clean_system: {
      text: "No hay caché de paquetes que limpiar en este sistema",
      hint: "{value}",
    },
    positive_whole_number: {
      text: "{name} debe ser un número entero positivo",
      hint: "Se recibió {value}.",
    },
    psutil_installed_disks_listed: {
      text: "psutil no está instalado, así que no se pueden listar los discos",
      hint: "Instala el extra web: pip install 'noust[web]'.",
    },
    unknown_cleanup_action: {
      text: "Acción de limpieza desconocida: {action}",
      hint: "Usa una de estas: {items}.",
    },
    cleanup_deletes: {
      text: "'{action}' elimina algo que quizá quieras recuperar",
      hint: "{effect}",
    },
    backups_summary: {
      text: "{count} copias de seguridad; su retención es un ajuste de las copias",
    },
    reduce_to: {
      text: "Reducirlo a {megabytes} MB",
    },
    releases_over_keep: {
      text: "{apps} aplicación(es) conservan más releases de las que tienen configuradas",
    },
  },
  streams: {
    firewall: {
      allowed_one: {
        text: "{backend} ahora permite 1 regla para este puerto",
      },
      allowed_several: {
        text: "{backend} ahora permite {count} reglas para este puerto",
      },
      unchanged: {
        text: "No se ha cambiado el cortafuegos",
      },
      unchanged_because: {
        text: "No se ha cambiado el cortafuegos: {note}",
      },
    },
    plan: {
      nothing_listens: {
        text: "Todavía no escucha nada en {target}: los visitantes serán rechazados hasta que el servicio esté en marcha",
      },
      open_to_everyone: {
        text: "{protocol} {port} estará abierto a todo el mundo",
      },
      open_to_everyone_without_login: {
        text: "{protocol} {port} estará abierto a todo el mundo; un servicio sin autenticación propia debería limitarse a direcciones conocidas",
      },
    },
    support: {
      config_unparsable: {
        text: "La configuración de nginx no se puede leer: {reason}",
      },
      config_unreadable: {
        text: "nginx no puede leer su propia configuración",
      },
      foreign_block: {
        text: "nginx.conf ya tiene un bloque stream que no incluye los puertos de Noust",
        hint: "Añade esta línea dentro y vuelve a intentarlo: {line_command}",
      },
      module_not_loaded: {
        text: "El módulo stream está compilado como módulo y nada lo carga",
        hint: "Instala el módulo con: {command}",
      },
      module_not_loaded_suse: {
        text: "El módulo stream está compilado como módulo y nada lo carga",
        hint: "Añade {line_command} al principio de nginx.conf.",
      },
      no_nginx: {
        text: "nginx no está instalado",
        hint: "Instálalo con: {command}",
      },
      no_stream_block: {
        text: "nginx.conf no tiene un bloque stream para los puertos de Noust",
        hint: "Añade esto en el nivel superior de nginx.conf (junto a http) y vuelve a intentarlo: {block_command}",
      },
      no_stream_module: {
        text: "Este nginx se compiló sin el módulo stream",
        hint: "Instala el módulo con: {command}",
      },
      no_stream_module_suse: {
        text: "Este nginx se compiló sin el módulo stream",
        hint: "openSUSE incluye nginx con stream; instala el paquete nginx de la distribución o de nginx.org.",
      },
    },
  },
  swap: {
    cloud_init: {
      text: "cloud-init está configurado con una sección swap:, así que vuelve a crear el swap en cada arranque. Quita esa sección o deja el swap a cloud-init.",
    },
    unsupported_container: {
      text: "Esto es un contenedor ({container}), donde el swap es del anfitrión: swapon se rechaza dentro de él.",
    },
  },
  terminal: {
    disabled: {
      text: "Los terminales están desactivados en este servidor",
      hint: "Un administrador los activa con: {command}",
    },
    limit_total: {
      text: "Hay {open} terminales abiertos, el máximo que permite este servidor",
      hint: "Cierra uno o sube terminal.max_sessions.",
    },
    limit_user: {
      text: "Ya tienes {open} terminales abiertos, el máximo que puede tener una persona",
      hint: "Cierra uno o sube terminal.max_sessions_per_user.",
    },
    server_control: {
      text: "El control {control} está en refused en este servidor, así que el terminal del propio servidor sigue desactivado",
      hint: "Ningún marco de cumplimiento lo pide: se fijó en Ajustes > Cumplimiento o con la línea de comandos. Para permitirlo: {command}",
    },
    server_framework: {
      text: "El marco de cumplimiento en vigor ({frameworks}) mantiene desactivado el terminal del propio servidor (el control {control} está en refused)",
      hint: "Una shell de root en el navegador es lo más cercano a root que tiene la consola. Para permitirlo de todos modos, lo cual queda registrado: {command}. O desactiva el marco: {turn_off_command}",
    },
    server_off: {
      text: "El terminal del propio servidor está desactivado (terminal.server.enabled)",
      hint: "Es una shell de root, así que sigue desactivado hasta que un administrador lo active: {command}",
    },
  },
  tunnels: {
    cloudflared_missing: {
      text: "cloudflared no está instalado",
      hint: "Noust lo instala desde el repositorio de paquetes de Cloudflare, {url}, con la clave con la que Cloudflare lo firma: ejecuta 'noust tunnel install-cloudflared' y después este comando otra vez.",
    },
    no_account: {
      text: "No hay ninguna cuenta de Cloudflare con la que gestionar un túnel",
      hint: "Añade una con Account > Cloudflare Tunnel:Edit: noust dns provider add NAME --kind cloudflare --token-stdin",
    },
    nothing_to_install: {
      text: "Aquí no hay nada que instalar: el conector de un túnel corre como un contenedor que Noust arranca él mismo",
      hint: "Crea el túnel: Docker descarga la imagen del conector la primera vez que arranca.",
    },
    store_sealed: {
      text: "El almacén de secretos está sellado",
      hint: "El conector de un túnel lee su token cuando arranca, solo, tras reiniciar la máquina, sin nadie que escriba una frase de paso. Usa los túneles en un servidor, o en una central cuyos secretos no estén sellados.",
    },
  },
  webserver_move: {
    approximate: {
      text: "{directive} (línea {line}) pasa como {result}",
    },
    compose_only: {
      text: "{domain} es una aplicación de Docker Compose, y esas solo las sirve nginx",
      hint: "Déjala detrás de nginx.",
    },
    confirm_handover: {
      text: "{target} tomará los puertos 80 y 443 de {source} para {count} sitio(s)",
      hint: "Todos los sitios quedan sin servicio los segundos que dura el cambio, y todo se deja como estaba si alguno no responde. Para seguir: confirma en la API, --yes en la línea de órdenes.",
    },
    confirm_live: {
      text: "{count} sitio(s) pasarán de {source} a {target}, que está sirviendo",
      hint: "{target} prueba cada sitio antes de activarlo, y se deja como estaba si no responde. Para seguir: confirma en la API, --yes en la línea de órdenes.",
    },
    console_site: {
      text: "{domain} es el nombre público de la consola, que Noust solo monta detrás de nginx",
      hint: "Quítalo antes con {command}, o deja el servidor web como está.",
    },
    included: {
      text: "La línea {line} incluye {path}, que no se traslada",
      hint: "La traducción no lee los archivos que un sitio incluye. Copia a mano lo que contiene ese archivo al sitio nuevo, o deja la aplicación donde está.",
    },
    left_behind: {
      text: "{name} es un sitio de {source} que Noust no puede mover",
      hint: "{source} dejaría de servirlo. Escribe tú su equivalente para {target} en {target_path}, o deja el servidor web como está.",
    },
    losses_to_accept: {
      text: "Los sitios nuevos no harán {count} cosa(s) que hacían los antiguos",
      hint: "Léelas en el plan. Para seguir de todos modos, acéptalas: accept_losses en la API, --accept-losses en la línea de órdenes.",
    },
    no_site: {
      text: "{domain} no tiene archivo de sitio en {source}",
      hint: "No hay nada que traducir. Despliega la aplicación otra vez para que tenga un sitio y planifica el cambio de nuevo.",
    },
    not_restored: {
      text: "No se pudo dejar todo como estaba",
      hint: "Lo que sigue dice qué quedó y dónde está. El registro de auditoría dice qué se movió.",
    },
    not_serving: {
      text: "{target} no arrancó",
      hint: "Su propio mensaje se muestra tal cual. {source} volvió a arrancar y los sitios están como estaban.",
    },
    operator_site: {
      text: "El sitio de {domain} es tuyo, no de Noust ({path})",
      hint: "Noust nunca reescribe un sitio que escribiste tú. Escribe tú su equivalente para {target} en {target_path} y planifica el cambio de nuevo: los dos archivos se dejan como están y solo se mueve la aplicación.",
    },
    partial_handover: {
      text: "{target} no está sirviendo: mover {count} de los {total} sitios dejaría a los demás sin servidor web",
      hint: "Los puertos 80 y 443 son de un solo servidor web a la vez. Mueve todos los sitios juntos: {command}",
    },
    protection: {
      text: "{directive} (línea {line}) protege el sitio, y {target} no tiene nada equivalente",
      hint: "El sitio nuevo no quedaría protegido así. Pon antes otra protección delante, o deja la aplicación donde está.",
    },
    rejected: {
      text: "{target} no aceptó el sitio traducido de {domain}",
      hint: "Su propio mensaje se muestra tal cual. No se cambió nada: corrige lo que nombra en el sitio de {source}, o deja la aplicación donde está.",
    },
    status_site: {
      text: "{domain} es el nombre público de la página de estado, que Noust solo monta detrás de nginx",
      hint: "Quítalo antes con {command}, o deja el servidor web como está.",
    },
    target_missing: {
      text: "{target} no está instalado en este servidor",
      hint: "Instálalo primero y planifica el cambio de nuevo: {command}",
    },
    tuning: {
      text: "{directive} (línea {line}) ajusta {source} y se deja fuera",
    },
    unanswered: {
      text: "{domain} no respondió a través de {target}",
      hint: "Lo que se probó y lo que dijo la unidad de la aplicación se muestra tal cual. Todo se dejó como estaba: {source} vuelve a servir los sitios.",
    },
    unknown: {
      text: "{domain} no es ni una aplicación ni un sitio detrás de {source}",
      hint: "Mira qué hay detrás de cada servidor web con: {command}",
    },
    unreadable: {
      text: "{source} no leería este sitio: {problem} (línea {line})",
      hint: "Corrige el sitio donde está, con el editor de su página, y planifica el cambio de nuevo.",
    },
    unsupported: {
      text: "{directive} (línea {line}) no tiene equivalente en {target}",
      hint: "El sitio nuevo no hará lo que hacía esa línea. Revisa el sitio después del cambio, o deja la aplicación donde está.",
    },
    variable: {
      text: "{directive} (línea {line}) lee {variable}, que {target} no puede dar",
      hint: "El sitio nuevo enviaría otra cosa en su lugar. Revísalo después del cambio, o deja la aplicación donde está.",
    },
    zero_downtime: {
      text: "{domain} funciona en modo sin cortes, que solo admite nginx",
      hint: "Apaga antes el modo y planifica el cambio de nuevo: {command}",
    },
  },
  apps: {
    mount_overlap: {
      text: "No se puede montar {target}: está dentro de {existing}, que {domain} ya monta (o al revés). Docker superpondría un montaje sobre el otro, y cuál lee el contenedor queda en el orden en que Docker los monta",
      hint: "Monta una ruta que no esté ni dentro ni alrededor de otra, o quita antes el montaje de {existing}.",
    },
    not_found: {
      text: "No se encuentra la aplicación {domain}",
      hint: "Ejecuta 'noust list' para ver qué hay desplegado.",
    },
    not_found_here: {
      text: "No se encuentra la aplicación {domain}",
      hint: "No hay nada desplegado en {app_path}. Despliégala con: noust create -d {domain}",
    },
    not_found_bare: {
      text: "No se encuentra la aplicación {domain}",
    },
    not_found_to_delete: {
      text: "No se encuentra la aplicación {domain}",
      hint: "No hay nada que eliminar; comprueba el dominio exacto con 'noust list'.",
    },
  },
  access_api: {
    no_such_binding: {
      text: "No hay ninguna asignación de acceso con id {binding_id} en {slug}",
      hint: "Consúltalas con GET /api/teams/<team>/access.",
    },
  },
  access_change: {
    already_resolved: {
      text: "El cambio {change_id} ya no está pendiente ({status})",
      hint: "Solo se puede confirmar un cambio pendiente.",
    },
    bad_id: {
      text: "Se rechaza el identificador de cambio pendiente {id}",
    },
    bad_status: {
      text: "Se rechaza el estado de cambio pendiente {status}",
    },
    busy: {
      text: "Otro cambio de SSH o del cortafuegos se está aplicando todavía",
      hint: "Espera a que termine y vuelve a intentarlo.",
    },
    no_timer: {
      text: "Noust no pudo armar el temporizador que deshace este cambio, así que no lo hizo",
      hint: "Un cambio de SSH o del cortafuegos solo se hace cuando puede deshacerse solo. Comprueba que systemd está en marcha (systemctl is-system-running).",
    },
    not_permanent: {
      text: "El cambio {change_id} no pudo hacerse permanente y se deshizo",
    },
    restore_refused: {
      text: "Se rechaza restaurar {path}: Noust nunca escribe ahí",
    },
    too_late: {
      text: "Demasiado tarde: el cambio {change_id} se está deshaciendo ahora mismo",
      hint: "Su ventana de confirmación terminó. Vuelve a aplicarlo si todavía lo quieres.",
    },
    undo_refused: {
      text: "Se rechaza ejecutar {argv} para deshacer un cambio",
    },
    unknown: {
      text: "No hay ningún cambio pendiente {change_id}",
    },
    unknown_listed: {
      text: "No hay ningún cambio pendiente {change_id}",
      hint: "Consúltalos con 'noust server security pending'.",
    },
    waiting_for_confirmation: {
      text: "Otro cambio está esperando confirmación (cambio {id})",
      hint: "Confírmalo o revierte antes: solo se puede deshacer con seguridad un cambio a la vez.",
    },
    not_applied: {
      text: "No se aplicó: {title}",
      hint: "{reasons}",
    },
    record_damaged: {
      text: "Un registro de cambio pendiente está dañado",
    },
    record_damaged_named: {
      text: "El registro del cambio {change_id} está dañado",
    },
  },
  firewall: {
    allow_only_unconfirmed: {
      text: "Solo una regla de permitir se hace sin ventana de confirmación",
      hint: "Denegar un puerto puede dejarte sin SSH, así que espera a que lo confirmes.",
    },
    bad_action: {
      text: "La acción de una regla es allow o deny",
    },
    bad_port: {
      text: "Un puerto es un número del 1 al 65535",
    },
    bad_protocol: {
      text: "Un protocolo es tcp, udp o any",
    },
    bad_source: {
      text: "«{source}» no es una dirección ni una red",
    },
    keeps_ssh_open: {
      text: "Se rechaza eliminar la regla que deja que todo el mundo llegue al puerto {port} ({what})",
      hint: "Con la política por defecto denegando, nadie podría abrir una sesión SSH nueva, tampoco el túnel de la central. Añade antes la regla que quieres y elimina después esta.",
    },
    no_changeable_firewall: {
      text: "Noust cambia reglas de ufw y de firewalld, y aquí no se usa ninguno",
      hint: "Instala un cortafuegos que Noust pueda cambiar: {value}; las reglas de nftables y de iptables solo se leen.",
    },
    no_such_rule: {
      text: "No hay ninguna regla de cortafuegos {rule_id}",
      hint: "Consulta las reglas con 'noust server security firewall status'.",
    },
    not_active: {
      text: "{backend} no está activo",
    },
    not_permanent: {
      text: "El cortafuegos no pudo hacer permanente «{title}», así que se deshizo",
    },
    origin_needs_one_port: {
      text: "Noust cambia el origen de una regla de un solo puerto, y «{spec}» no lo es",
      hint: "Para esta, añade la regla que quieres y elimina después esta.",
    },
    port_in_use: {
      text: "Se rechazó la regla «{action}» para el puerto {port}: {what} escucha ahí",
      hint: "Cerrarlo podría cortar las sesiones SSH abiertas ahora y el túnel de una central. Para limitar quién llega, permite las direcciones que usas y deja que la política por defecto cierre el resto.",
    },
    read_only: {
      text: "Este cortafuegos se abrió solo para leer",
    },
    refused: {
      text: "El cortafuegos rechazó «{items}»",
    },
    refused_undone: {
      text: "El cortafuegos rechazó «{items}», así que se deshizo el cambio",
    },
    rule_already_admits: {
      text: "La regla ya admite desde {value}",
    },
    rule_covers_more: {
      text: "La regla «{spec}» cubre más que el puerto {port}",
      hint: "Elimínala por separado en las reglas del cortafuegos y añade las que quieras para cada puerto.",
    },
    rule_exists: {
      text: "Ya hay una regla para {proto} puerto {port} desde {value}",
      hint: "Elimina la regla que no quieras o elige otro origen.",
    },
    rule_other_port: {
      text: "La regla «{spec}» no es del puerto {port}",
      hint: "Solo se sustituye por la nueva una regla que permite el puerto que se abre.",
    },
    state_unreadable: {
      text: "No se pudo leer el estado del cortafuegos",
    },
    turns_on_ufw_only: {
      text: "Noust solo activa ufw",
      hint: "Para firewalld, permite SSH en la zona por defecto con 'firewall-offline-cmd --add-service=ssh', luego 'systemctl enable --now firewalld', sin cerrar esta sesión.",
    },
    ufw_active: {
      text: "ufw ya está activo",
    },
    origin_cuts_ssh: {
      text: "Se rechaza cambiar quién llega al puerto {port} ({what}) a {origin}",
      hint: "Cortaría las sesiones SSH abiertas ahora ({sessions}) y podría dejar fuera el túnel de una central. Elige una red que incluya la dirección desde la que estás conectado, o añade antes la regla que quieres y elimina esta cuando hayas comprobado que funciona.",
    },
    origin_locks_out: {
      text: "Se rechaza cambiar quién llega al puerto {port} ({what}) a {origin}",
      hint: "No dejaría a nadie con acceso para abrir una sesión SSH nueva ni para llegar a la consola: la política por defecto deniega y nada más los admite.",
    },
  },
  security: {
    bad_ip: {
      text: "{address} no es una dirección IP",
    },
    fail2ban_not_running: {
      text: "fail2ban no está en marcha",
      hint: "Instálalo primero: noust server security fail2ban install",
    },
    no_nginx_log: {
      text: "nginx no está instalado aquí, así que no hay registro que vigilar",
    },
    no_such_check: {
      text: "No existe la comprobación {check_id}",
    },
    no_such_fix: {
      text: "No hay ninguna corrección automática {action}",
    },
    no_such_operation: {
      text: "No existe la operación de seguridad {operation}",
    },
    nothing_to_fix: {
      text: "La comprobación {check_id} no tiene nada que corregir",
      hint: "Vuelve a ejecutar las comprobaciones: puede que ya se haya superado.",
    },
    no_automatic_fix: {
      text: "La comprobación {check_id} no tiene aquí una corrección automática",
      hint: "{steps}",
    },
    no_fail2ban_here: {
      text: "Noust no puede instalar fail2ban aquí",
      hint: "{install_hint}",
    },
  },
  security_api: {
    bad_date: {
      text: "{text} no es una fecha",
      hint: "Usa 2026-12-31 o 2026-12-31T18:00:00Z.",
    },
    no_accepted_risk: {
      text: "No hay ningún riesgo aceptado para {check_id}",
    },
    no_such_ssh_fix: {
      text: "No existe la corrección de SSH {fix}",
    },
  },
  ssh: {
    already_resolved: {
      text: "El cambio {change_id} ya no está pendiente ({status})",
    },
    config_rejected: {
      text: "sshd rechazó la configuración nueva, así que no se cambió nada",
      hint: "Sus propias palabras van debajo.",
    },
    keys_of_root_only: {
      text: "Noust gestiona las claves de root y de las cuentas que pueden llegar a serlo; {user} no es una de ellas",
      hint: "Cuentas: {value}.",
    },
    login_history_unreadable: {
      text: "Noust no puede leer el historial de accesos de sshd, así que no puede ver una sesión nueva",
      hint: "{error}. El cambio se deshace solo a las {deadline}; para conservarlo, hazlo a mano mientras otra sesión sigue abierta.",
    },
    no_effect_undone: {
      text: "El cambio no surtió efecto, así que se deshizo",
      hint: "sshd usa el primer valor que lee. Mueve o quita la línea que gana y vuelve a aplicar:\n{items}",
    },
    no_new_login: {
      text: "Ninguna sesión SSH nueva desde el cambio",
      hint: "Mantén abierta esta sesión, abre una sesión SSH NUEVA en este servidor y confirma otra vez cuando haya entrado. Si no puede entrar, no hagas nada: el cambio se deshace solo a las {deadline}.",
    },
    no_such_fix: {
      text: "No existe la corrección de SSH {name}",
      hint: "Usa una de estas: {items}.",
    },
    no_such_key: {
      text: "{user} no tiene la clave {fingerprint}",
      hint: "Consulta las claves con 'noust server security ssh keys'.",
    },
    nothing_to_do: {
      text: "Nada que hacer: sshd ya usa {items}",
    },
    reload_failed_undone: {
      text: "sshd no pudo recargarse, así que se deshizo el cambio",
    },
    key_removal_refused: {
      text: "Se rechaza quitar {fingerprint} de {user}",
      hint: "{blockers}\nFuerza la acción solo si estás seguro (--force).",
    },
    no_authorized_keys: {
      text: "sshd no lee ningún archivo authorized_keys para {user}",
      hint: "{reason}",
    },
  },
  sshd: {
    dropin_not_noust: {
      text: "{dropin} existe y no lo escribió Noust",
      hint: "Noust guarda sus ajustes de sshd solo en ese archivo. Mueve lo que contiene a otro archivo de /etc/ssh/sshd_config.d/ y vuelve a intentarlo.",
    },
    keyword_refused: {
      text: "Noust no escribe la palabra clave de sshd {keyword}",
    },
    no_effective_config: {
      text: "sshd no informó de su configuración efectiva",
      hint: "Ejecuta 'sshd -T' como root para ver por qué; un sshd que no puede mostrar su configuración tampoco aceptaría recargarla.",
    },
    not_under_systemd: {
      text: "sshd no se ejecuta bajo systemd, así que Noust no puede recargarlo",
      hint: "Inícialo (systemctl start ssh, o sshd en RHEL y SUSE) y vuelve a intentarlo.",
    },
    symlink_refused: {
      text: "Se rechaza usar {path}: es un enlace simbólico",
      hint: "Noust escribe este archivo él mismo; quita el enlace y vuelve a intentarlo.",
    },
    value_refused: {
      text: "Se rechaza el valor {value} para {name}",
    },
    cannot_read: {
      text: "No se puede leer {path}",
    },
  },
  access_changes: {
    firewall_allow: {
      text: "Permitir {port} desde {source}",
    },
    firewall_allow_any: {
      text: "Permitir {port} desde cualquier origen",
    },
    firewall_allow_any_replacing: {
      text: "Permitir {port} desde cualquier origen y eliminar {rules}",
    },
    firewall_allow_replacing: {
      text: "Permitir {port} desde {source} y eliminar {rules}",
    },
    firewall_delete: {
      text: "Eliminar la regla «{rule}» del cortafuegos",
    },
    firewall_deny: {
      text: "Denegar {port} desde {source}",
    },
    firewall_deny_any: {
      text: "Denegar {port} desde cualquier origen",
    },
    firewall_deny_any_replacing: {
      text: "Denegar {port} desde cualquier origen y eliminar {rules}",
    },
    firewall_deny_replacing: {
      text: "Denegar {port} desde {source} y eliminar {rules}",
    },
    firewall_disable: {
      text: "Desactivar ufw",
    },
    firewall_enable: {
      text: "Activar ufw, denegando la entrada por defecto",
    },
    firewall_source: {
      text: "Cambiar el origen de {port} de {old} a {source}",
    },
    firewall_source_from_any: {
      text: "Cambiar el origen de {port} de cualquier origen a {source}",
    },
    firewall_source_to_any: {
      text: "Cambiar el origen de {port} de {old} a cualquier origen",
    },
    firewall_stop: {
      text: "Detener firewalld",
    },
    ssh_disable_passwords: {
      text: "Desactivar el acceso por contraseña en SSH",
    },
    ssh_no_empty_passwords: {
      text: "Rechazar los accesos con una contraseña vacía",
    },
    ssh_root_no: {
      text: "Rechazar los accesos de root por SSH",
    },
    ssh_root_prohibit_password: {
      text: "Permitir que root entre por SSH solo con una clave",
    },
    ssh_sensible_defaults: {
      text: "Aplicar límites razonables a SSH",
    },
    ssh_verbose_logging: {
      text: "Registrar la huella de la clave en cada acceso por SSH",
    },
  },
  accounts_api: {
    exception_force_id: {
      text: "No hay ninguna excepción en vigor con id {exception_id}",
    },
    own_account_change_person: {
      text: "No puedes cambiar la persona de tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
    own_account_change_role: {
      text: "No puedes cambiar el rol de tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
    own_account_disable: {
      text: "No puedes desactivar tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
    own_account_enable: {
      text: "No puedes activar tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
    own_account_remove: {
      text: "No puedes quitar tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
    own_account_reset_second_factor: {
      text: "No puedes restablecer el segundo factor de tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
    own_account_unlock: {
      text: "No puedes desbloquear tu propia cuenta",
      hint: "Otro administrador puede hacerlo, o root con 'noust user'.",
    },
  },
  accounts_model: {
    e_mail_address: {
      text: "No es una dirección de correo: {value}",
      hint: "Usa una dirección como maria@example.com.",
    },
    invalid_display_name: {
      text: "El nombre para mostrar no es válido",
      hint: "Usa como máximo {max_display_name} caracteres imprimibles.",
    },
    invalid_person_reference: {
      text: "La referencia de la persona no es válida",
      hint: "Usa como máximo {max_person_ref} caracteres imprimibles, como un correo.",
    },
    invalid_username: {
      text: "El nombre de usuario no es válido: {value}",
      hint: "Usa de 2 a 64 letras minúsculas, dígitos, '.', '-' o '_', empezando por una letra o un dígito, como 'maria' o 'maria.adm'.",
    },
    unknown_role: {
      text: "Rol desconocido: {value}",
      hint: "Usa uno de estos: {items}.",
    },
    username_reserved: {
      text: "El nombre de usuario {name} está reservado",
      hint: "Ya nombra algo en el registro de auditoría. Elige otro.",
    },
  },
  auth_files: {
    create_noust_web_state: {
      text: "No se puede crear el directorio de estado web de Noust {path}",
      hint: "El panel web guarda ahí su clave de firma, las sesiones y el registro de auditoría. Créalo como root con 'install -d -m 700 {path}', o indica al panel un lugar con permiso de escritura con {state_dir_env}=/ruta/al/directorio.",
    },
    look: {
      text: "No se puede buscar {path}",
      hint: "El panel web guarda sus credenciales donde solo su propietario puede leerlas. Ejecútalo como root, o apunta {state_dir_env} a un directorio tuyo.",
    },
    write: {
      text: "No se puede escribir {path}",
      hint: "Ejecuta el panel web como root, o apunta {state_dir_env} a un directorio del que sea propietario el usuario actual.",
    },
  },
  auth_records: {
    address_network: {
      text: "No es una dirección ni una red: {entry}",
      hint: "Usa direcciones o CIDR, como 203.0.113.7 o 10.0.0.0/8.",
    },
  },
  auth_scopes: {
    credential_scope_requires_issue: {
      text: "El alcance de esta credencial es «{granted}», y {method} {path} exige «{required}». Emite un token con el alcance adecuado en Ajustes, o con POST /api/auth/tokens.",
    },
  },
  auth_sessions: {
    open_web_session_database: {
      text: "No se puede abrir la base de datos de sesiones web {path}",
      hint: "Ejecuta el panel web como root, o apunta {state_dir_env} a un directorio del que sea propietario el usuario actual.",
    },
  },
  local_login: {
    list_usernames: {
      text: "{setting_exempt} debe ser una lista de nombres de usuario",
      hint: "Se recibió {value}.",
    },
    most_accounts_keep_their: {
      text: "Como máximo {max_exempt} cuentas conservan su contraseña",
      hint: "La lista de emergencia debe ser corta.",
    },
    sign_password_passkey_turned: {
      text: "El inicio de sesión con contraseña o con llave de acceso está desactivado en este servidor",
      hint: "Usa el inicio de sesión con el proveedor de identidad de tu organización.",
    },
    nobody_cutting_link: {
      text: "Cortar este vínculo dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
    nobody_disabling_directory: {
      text: "Desactivar el directorio {name} dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
    nobody_disabling_provider: {
      text: "Desactivar el proveedor {name} dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
    nobody_removing_directory: {
      text: "Quitar el directorio {name} dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
    nobody_removing_provider: {
      text: "Quitar el proveedor {name} dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
    nobody_this_change: {
      text: "Este cambio dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
    nobody_turning_off: {
      text: "Desactivar el inicio de sesión con contraseña dejaría este servidor sin nadie que pueda administrarlo",
      hint: "Vincula antes a un administrador o a un responsable de seguridad con un proveedor de identidad activo ('noust auth oidc link'), o nombra una cuenta de emergencia que conserve su contraseña ('noust auth local-login exempt add NOMBRE').",
    },
  },
  passkeys: {
    already_passkeys_account: {
      text: "Esta cuenta ya tiene {max_passkeys_per_owner} llaves de acceso",
      hint: "Quita una que ya no uses antes de añadir otra.",
    },
    invalid_passkey_name: {
      text: "El nombre de la llave de acceso no es válido",
      hint: "Usa de 1 a {max_name_length} caracteres imprimibles, como 'Portátil de la oficina'.",
    },
    passkey_already_registered: {
      text: "Esta llave de acceso ya está registrada aquí",
      hint: "Cada llave de acceso se añade una sola vez; prueba con otro autenticador.",
    },
    passkey_id: {
      text: "No tienes ninguna llave de acceso con id {passkey_id}",
      hint: "Consulta las tuyas con GET /api/auth/passkeys.",
    },
    passkey_id_2: {
      text: "No hay ninguna llave de acceso con id {passkey_id}",
      hint: "Consúltalas con 'noust passkey list'.",
    },
    passkey_saved: {
      text: "No se guardó la llave de acceso",
      hint: "Vuelve a intentarlo.",
    },
    passkey_second_factor: {
      text: "Esta llave de acceso es tu único segundo factor",
      hint: "Añade antes otra llave de acceso u otro autenticador. Si perdiste los demás, pide a un responsable de seguridad que restablezca tu segundo factor.",
    },
    server_accepts_passkeys_bound: {
      text: "Este servidor solo acepta llaves de acceso ligadas a un dispositivo, y esta puede estar sincronizada",
      hint: "Usa una llave de seguridad o un autenticador ligado al dispositivo, o permite las llaves de acceso sincronizadas con web.passkeys.allow_synced.",
    },
    bad_rp_id: {
      text: "web.passkeys.rp_id no es un nombre de host: {rp_id}",
      hint: "Ponle el nombre de la consola, como noust.example.com, o quítalo.",
    },
    host_mismatch: {
      text: "Las llaves de acceso de esta consola pertenecen a {chosen}, y se ha abierto como {host}",
      hint: "Ábrela en {chosen} (o en un nombre bajo él), o cambia web.passkeys.rp_id.",
    },
    insecure: {
      text: "Las llaves de acceso necesitan HTTPS en un nombre distinto de localhost",
      hint: "Los navegadores solo ofrecen llaves de acceso por HTTPS o en http://localhost. Sirve {host} con un certificado que el navegador reconozca, o llega a este servidor por un túnel SSH en http://localhost:<puerto>.",
    },
    ip_address_name: {
      text: "Las llaves de acceso no funcionan desde una dirección como {host}",
      hint: "Los navegadores solo ofrecen llaves de acceso a un sitio con nombre. Dale a esta consola un nombre con un certificado que el navegador reconozca, o llega a este servidor por un túnel SSH en http://localhost:<puerto>.",
    },
    ip_address_open: {
      text: "Las llaves de acceso no funcionan desde una dirección como {host}",
      hint: "Los navegadores solo ofrecen llaves de acceso a un sitio con nombre. Abre {public} en su lugar, o llega a este servidor por un túnel SSH en http://localhost:<puerto>.",
    },
    library_missing: {
      text: "Las llaves de acceso necesitan una biblioteca que este servidor no tiene",
      hint: "{install}",
    },
    no_host: {
      text: "Esta petición no indica un host al que se puedan ligar las llaves de acceso",
      hint: "Abre la consola por su nombre, como https://noust.example.com.",
    },
    session_required: {
      text: "Las llaves de acceso se gestionan desde una sesión de navegador con sesión iniciada",
      hint: "Inicia sesión en la consola desde un navegador; los tokens no pueden tener llaves de acceso.",
    },
  },
  passwords: {
    password_contains_server_name: {
      text: "La contraseña contiene el nombre de este servidor",
      hint: "Usa una frase de paso que no incluya el nombre de la máquina.",
    },
    password_contains_username: {
      text: "La contraseña contiene el nombre de usuario",
      hint: "Usa una frase de paso que no incluya el nombre de la cuenta.",
    },
    password_longer_characters: {
      text: "La contraseña tiene más de {max_password_length} caracteres",
      hint: "Usa una frase de paso más corta.",
    },
    password_repeats_too_few: {
      text: "La contraseña repite muy pocos caracteres distintos",
      hint: "Usa una frase de paso con más variedad.",
    },
    password_shorter_characters: {
      text: "La contraseña tiene menos de {min_length} caracteres",
      hint: "Usa una frase de paso más larga: varias palabras sin relación se recuerdan con facilidad.",
    },
  },
  session: {
    authentication_system_initialized: {
      text: "El sistema de autenticación no está inicializado",
    },
    missing_invalid_csrf_token: {
      text: "Falta el token CSRF o no es válido. Envía el valor de la cookie {csrf_cookie_name} en la cabecera {csrf_header_name}, o autentícate con un token Bearer.",
    },
  },
  scim: {
    console_credential: {
      text: "Esta es una credencial de la consola, no el token de una fuente de aprovisionamiento",
      hint: "Dale al proveedor de identidad el token con el que se creó la fuente ('noust auth scim').",
    },
  },
  signin: {
    account_password_credential: {
      text: "Solo una cuenta tiene contraseña; esta credencial no es una cuenta.",
    },
    account_second_factor_turned: {
      text: "El segundo factor de una cuenta no se puede desactivar",
      hint: "Toda cuenta conserva uno. Para sustituirlo, pide a un responsable de seguridad que lo restablezca.",
    },
    active_session_matches_prefix: {
      text: "Ninguna sesión activa coincide con ese prefijo. Puede que haya caducado.",
    },
    address_network_use_203: {
      text: "No es una dirección ni una red: {exc}. Usa 203.0.113.7 o 10.0.0.0/8.",
    },
    api_token_id: {
      text: "No hay ningún token de API con id {token_id}",
    },
    api_token_issue_api: {
      text: "Un token de API no puede emitir tokens de API.",
    },
    central_fleet_token_restricted: {
      text: "El token de flota de una central no está restringido aquí; quita el servidor en su lugar.",
    },
    central_fleet_token_revokes: {
      text: "Aquí solo el token de flota de una central se revoca a sí mismo; revoca los demás en Ajustes.",
    },
    code_accepted_scan_qr: {
      text: "No se aceptó ese código. Escanea el QR de nuevo e introduce un código nuevo.",
    },
    code_accepted_two_factor: {
      text: "No se aceptó ese código. La verificación en dos pasos sigue activada.",
    },
    credential_browser_session_other: {
      text: "Esta credencial no es una sesión del navegador; no hay otra sesión que dejar abierta.",
    },
    credential_list_api_tokens: {
      text: "Esta credencial no puede listar los tokens de API.",
    },
    person_accepts_notice_credential: {
      text: "Solo una persona acepta las condiciones de uso; esta credencial no lo es.",
    },
    sudo_mode_asks_account: {
      text: "El modo sudo pide la contraseña de la cuenta, y esta cuenta no tiene",
      hint: "Inicia sesión con su proveedor de identidad. Dale una contraseña, que solo guardará para esto: 'noust user invite NOMBRE' deja que su propietario la ponga, con su autenticador.",
    },
    sudo_mode_needs_second: {
      text: "El modo sudo necesita un segundo factor, y esta cuenta no tiene ninguno",
      hint: "Registra antes un autenticador: POST /api/auth/2fa/enroll.",
    },
    credentials_refused: {
      text: "El usuario o la contraseña no son correctos",
      hint: "Comprueba el usuario, la contraseña y el código, y vuelve a intentarlo.",
    },
    enter_code: {
      text: "Introduce un código de tu autenticador o un código de respaldo.",
    },
    expired: {
      text: "Este inicio de sesión ha caducado. Vuelve a empezar con tu usuario y tu contraseña.",
    },
    expired_provider: {
      text: "Este inicio de sesión ha caducado. Vuelve a empezar con tu proveedor.",
    },
    invalid_credentials: {
      text: "El usuario o la contraseña no son correctos.",
    },
    invalid_directory_login: {
      text: "El usuario o la contraseña no son correctos.",
    },
    invalid_token: {
      text: "El token no es correcto.",
    },
    invalid_totp: {
      text: "El código de verificación no es correcto.",
    },
    second_factor_code: {
      text: "La verificación en dos pasos está activada. Incluye {field}.",
    },
    second_factor_either: {
      text: "La verificación en dos pasos está activada. Incluye {field} o usa una llave de acceso: POST {where}.",
    },
    second_factor_passkey: {
      text: "Este inicio de sesión tiene ahora una llave de acceso. Úsala: POST {where}.",
    },
    locked_out: {
      text: "Demasiados intentos fallidos. Bloqueado durante {seconds} segundos.",
    },
    reset_unavailable: {
      text: "Este servidor no restablece contraseñas por correo.",
      hint: "Pide una invitación nueva a un responsable de seguridad.",
    },
  },
  token_activity: {
    intervention_token: {
      text: "Este token no tiene la intervención número {n}",
    },
    needs_deploy: {
      text: "Esto necesita el permiso '{permission}' en {domain}",
      hint: "Pídeselo a un administrador de su equipo.",
    },
    schema_changed: {
      text: "Volver atrás pasa por un despliegue que cambió el esquema de la base de datos, en {apps}",
      hint: "Noust devuelve el código, nunca la base de datos: confírmalo para esas aplicaciones (schema_changed_ok) o déjalas fuera.",
    },
    undo_unavailable: {
      text: "Ninguna de las aplicaciones pedidas se puede dejar como estaba.",
      hint: "Lee el plan de esta intervención para ver por qué no se puede dejar como estaba cada una.",
    },
  },
  tokens: {
    api_token_named_already: {
      text: "Ya existe un token de API llamado {cleaned}",
      hint: "Los nombres son únicos, también entre los tokens revocados, para que una línea de auditoría que nombre uno nombre siempre una sola cosa. Elige otro nombre.",
    },
    api_token_names_1: {
      text: "Los nombres de los tokens de API tienen de 1 a 64 caracteres",
      hint: "Pon al token el nombre de lo que lo va a usar, como 'ci-deploy'.",
    },
    api_tokens_act_sudo: {
      text: "Los tokens de API no pueden actuar en modo sudo en este servidor",
      hint: "Haz lo que necesite confirmación desde la consola, como una persona.",
    },
    api_tokens_last_most: {
      text: "Los tokens de API duran como máximo {token_max_days} días en este servidor",
      hint: "Pide {longest} horas o menos y emite uno nuevo entonces. Un marco de cumplimiento lo exige: noust compliance status.",
    },
    assistant_token_acts_person: {
      text: "El token del asistente actúa por una persona y nunca en modo sudo",
      hint: "Emítelo para una cuenta, sin allow_elevated: lo que necesita la confirmación de una persona lo hace esa persona, en la consola.",
    },
    fleet_token_issued: {
      text: "Aquí no se puede emitir un token de flota",
      hint: "Los tokens de flota se crean en este servidor con 'noust fleet authorize --central-key CLAVE --name <central>', que también instala la clave SSH restringida de la central y muestra el código de unión para ella.",
    },
    name_of_a_central: {
      text: "Los nombres de token que empiezan por fleet- son los de una central",
      hint: "Ponle otro nombre, por ejemplo «ci-deploy». Los tokens que ya lo tienen siguen funcionando.",
    },
    prefix_matches_sessions: {
      text: "El prefijo {candidate} coincide con {count} sesiones",
      hint: "Envía más caracteres del id de la sesión para que coincida exactamente una.",
    },
    reach: {
      text: "{username} no tiene ningún rol en ese {kind}, así que no se puede limitar un token a él",
      hint: "Un token ligado a un ámbito solo lo puede emitir quien tiene un rol en él: dale antes uno a la cuenta ('noust access grant').",
    },
    read_two_factor_state: {
      text: "No se puede leer el archivo de estado de la verificación en dos pasos {path}",
      hint: "Ejecuta el panel web como el usuario que es su propietario, o elimina el archivo para desactivar a propósito la verificación en dos pasos.",
    },
    read_web_signing_key: {
      text: "No se puede leer la clave de firma web {secret_file}",
      hint: "El panel web debe ejecutarse como el usuario que es propietario de la clave. Ejecútalo como root, o apunta {state_dir_env} a un directorio tuyo.",
    },
    server_api_token_belongs: {
      text: "En este servidor un token de API pertenece a una cuenta",
      hint: "Emítelo con la sesión de esa cuenta, o desde la línea de órdenes con 'noust token create NOMBRE --owner USUARIO'.",
    },
    session_id_prefix: {
      text: "No es un prefijo de id de sesión: {prefix}",
      hint: "Los prefijos son los primeros caracteres de un id de sesión como los lista GET /api/auth/sessions: hexadecimales, al menos seis.",
    },
    session_using: {
      text: "Esa es la sesión que estás usando",
      hint: "Revocar la sesión actual desde aquí dejaría al navegador con cookies muertas. Usa Cerrar sesión, o POST /api/auth/logout.",
    },
    token_bound_team_project: {
      text: "Un token ligado a un equipo, proyecto o entorno pertenece a una cuenta",
      hint: "Emítelo con la sesión de esa cuenta, o con '--owner USUARIO'.",
    },
    token_expiry_positive_number: {
      text: "La caducidad del token debe ser un número positivo de horas",
      hint: "Omítela por completo para un token que solo muere al revocarlo.",
    },
    token_hold_more_owner: {
      text: "Un token no puede tener más permisos que su propietario: {items}",
      hint: "El rol {role} no los tiene; déjalos fuera.",
    },
    token_hold_more_owner_2: {
      text: "Un token no puede tener más permisos que su propietario: {items}",
      hint: "Quien lo emite no los tiene; déjalos fuera.",
    },
    token_takes_preset_list: {
      text: "Un token toma un preajuste o una lista de permisos, no ambos",
      hint: "Indica solo el preajuste, o nombra tú los permisos.",
    },
    two_factor_authentication_already: {
      text: "La verificación en dos pasos ya está activada",
      hint: "Desactívala con un código actual antes de registrar un autenticador nuevo.",
    },
    two_factor_authentication_enabled: {
      text: "La verificación en dos pasos no está activada",
      hint: "No hay nada que desactivar. Regístrala antes en Ajustes.",
    },
    two_factor_authentication_enabled_2: {
      text: "La verificación en dos pasos no está activada",
      hint: "No hay nada que regenerar. Regístrala antes en Ajustes.",
    },
    two_factor_enrolment_progress: {
      text: "No hay ningún registro de verificación en dos pasos en curso",
      hint: "Empieza uno antes: POST /api/auth/2fa/enroll, o Activar en Ajustes.",
    },
    two_factor_state_file: {
      text: "El archivo de estado de la verificación en dos pasos {path} está dañado",
      hint: "Noust se niega a adivinar si estaba activada. Restaura el archivo desde una copia, o elimínalo con 'rm {path}' para desactivar a propósito el segundo factor.",
    },
    unknown_api_token_scope: {
      text: "Alcance de token de API desconocido: {scope}",
      hint: "Usa uno de estos: {items}.",
    },
    local_source_needs_person: {
      text: "Para desplegar desde una ruta de este servidor hace falta el token de acceso o una sesión de la consola",
      hint: "Los tokens de API despliegan desde la dirección de un repositorio. Para desplegar un directorio de esta máquina, usa la consola (te pide confirmar que eres tú) o «noust create» en el servidor.",
    },
    unknown_caller_api_token: {
      text: "Llamador desconocido para un token de API: {caller}",
      hint: "Usa uno de estos: {items}, o ninguno.",
    },
    unknown_permissions: {
      text: "Permisos desconocidos: {items}",
      hint: "GET /api/auth/roles lista todos los permisos que existen.",
    },
    web_signing_key_exists: {
      text: "La clave de firma web {secret_file} existe pero está vacía",
      hint: "Noust se niega a inventar una clave nueva en silencio, porque eso cierra la sesión de todos los operadores y oculta lo que truncó el archivo. Restaura el archivo desde una copia, o elimínalo con 'rm {secret_file}' para empezar de cero, lo que revoca todas las sesiones existentes a propósito.",
    },
    child_outlives_parent: {
      text: "Un token emitido con otro no caduca después que él",
      hint: "Deja la caducidad vacía para tomar lo que le queda al token que lo emite, o pide como mucho {hours} horas.",
    },
    child_wider_networks: {
      text: "Un token emitido con otro solo se acepta desde las redes de ese",
      hint: "Deja las redes vacías para tomar las del token que lo emite, o indica redes dentro de ellas: {networks}.",
    },
    token_acts_on_itself: {
      text: "Un token solo se cambia y se revoca a sí mismo",
      hint: "Inicia sesión para cambiar el resto de tus tokens, o usa un token que tenga accounts.manage.",
    },
    token_gives_beyond_itself: {
      text: "Un token no da a otro una red desde la que él mismo no se acepta",
      hint: "Inicia sesión para darle esas redes, o indica redes dentro de las de este token.",
    },
    token_widens_itself: {
      text: "Un token no puede ampliar las redes desde las que se acepta",
      hint: "Inicia sesión para ampliarlas. Un token solo puede reducir sus propias redes.",
    },
    whoever_governs_accounts_issue: {
      text: "Solo quien gobierna las cuentas puede emitir un token de API que actúe en modo sudo",
      hint: "Pide a un administrador que lo emita, o emite el token sin allow_elevated y haz lo que necesite confirmación desde la consola, como una persona.",
    },
  },
  webauthn: {
    passkeys_need_cryptography_library: {
      text: "Las llaves de acceso necesitan la biblioteca cryptography, que no está instalada aquí",
      hint: "Instala python3-cryptography (python311-cryptography en openSUSE Leap), o pip install 'noust[web]', y reinicia noust-web. Python dijo: {exc}",
    },
  },
  team_access: {
    governs_members: {
      text: "{role_name} gobierna a los miembros de un equipo, y el ámbito «{kind}» no los tiene",
      hint: "Da 'admin' en el ámbito «{kind}», o {role_name} en el equipo.",
    },
    name_environment: {
      text: "Indica el entorno",
      hint: "Pon el slug del entorno (environment=SLUG).",
    },
    name_project: {
      text: "Indica el proyecto",
      hint: "Pon el slug del proyecto (project=SLUG).",
    },
    name_team: {
      text: "Indica el equipo",
      hint: "Pon el slug del equipo (team=SLUG).",
    },
    no_such_account: {
      text: "No hay ninguna cuenta llamada {username}",
      hint: "Consulta las cuentas con 'noust user list', o invita a la persona.",
    },
    no_such_role: {
      text: "No hay ningún rol llamado {role}",
      hint: "Consúltalos con 'noust access role list'.",
    },
    role_not_ownable: {
      text: "El rol {role_name} no tiene nada que pueda tener el ámbito «{kind}»",
      hint: "Un equipo, un proyecto o un entorno pueden tener permisos sobre sus aplicaciones, bases de datos y copias de seguridad; este rol no tiene ninguno de ellos.",
    },
  },
  app_deploy_api: {
    application_found: {
      text: "No se encuentra la aplicación {validated}",
    },
    applications_more_call_deploys: {
      text: "{count} aplicaciones son más de las que despliega una llamada ({max_batch})",
      hint: "Divide la lista en varias llamadas.",
    },
    commit_tag_both_name: {
      text: "Un commit y un tag indican a la vez qué desplegar",
      hint: "Indica solo uno.",
    },
    image_tag_version_deploy: {
      text: "La etiqueta de una imagen es la versión que se despliega: un commit o un tag no valen",
      hint: "Despliega la etiqueta de la imagen, o un commit del repositorio, pero no ambos.",
    },
    pull_request_number_1: {
      text: "El número de un pull request es 1 o más",
      hint: "Indica el número que muestra el servidor de código.",
    },
    pull_request_preview_rebuilt: {
      text: "Una vista previa de un pull request se recompila desde su rama: {others} no se aplica",
      hint: "Pide solo la vista previa, o despliega la aplicación.",
    },
    run_image_registry: {
      text: "{domain} no ejecuta una imagen de un registro",
      hint: "Una etiqueta de imagen solo tiene sentido en una aplicación desplegada con --image. Despliega las demás por commit o tag.",
    },
  },
  appdir_releases: {
    active_release_roll_back: {
      text: "No hay ninguna release activa desde la que volver atrás",
      hint: "{current_link} no apunta a ninguna release. {value} Indica explícitamente la que quieres activar.",
    },
    claim_release_directory: {
      text: "No se pudo reservar un directorio de release en {releases_dir}",
      hint: "Ya estaban usados {max_name_attempts} nombres para {stamp}. Busca un proceso desbocado que cree releases y vuelve a intentarlo.",
    },
    commit_id: {
      text: "{commit} no es un id de commit",
      hint: "Pasa el hash completo o abreviado de `git rev-parse HEAD`, o None para un origen que no es un checkout de git.",
    },
    instance_zero_downtime_application: {
      text: "{color} no es una instancia de una aplicación sin cortes",
      hint: "Las instancias son blue y green.",
    },
    keep_releases: {
      text: "No se pueden conservar {keep} releases",
      hint: "Conserva al menos 1 release. Una release es el código de la aplicación; podarlas todas no dejaría nada que ejecutar ni a lo que volver.",
    },
    persistent_path_path_inside: {
      text: "La ruta persistente {raw} no es una ruta dentro de la aplicación",
      hint: "Las rutas persistentes son relativas a la raíz de la aplicación, como 'storage' o 'public/uploads', y no pueden ser absolutas ni contener '..'.",
    },
    plain_directory: {
      text: "{colors_dir} no es un directorio normal",
      hint: "Un enlace simbólico o un archivo ahí haría que Noust escribiera en otro sitio. Quítalo; Noust vuelve a crear el directorio.",
    },
    point_release: {
      text: "No se pudo apuntar {current_link} a la release {release_id}",
      hint: "{error}. No cambió nada: {value}",
    },
    real_directory_release_link: {
      text: "{current_link} es un directorio real, no un enlace a una release",
      hint: "Esta aplicación no usa la disposición por releases. Migra la aplicación explícitamente antes de activar releases.",
    },
    real_directory_release_link_2: {
      text: "{workers_link} es un directorio real, no un enlace a una release",
      hint: "Noust guarda ahí solo un enlace. Saca lo que contiene; Noust vuelve a crear el enlace.",
    },
    refusing_create_plain_directory: {
      text: "Se rechaza crear {shared}: {blocked} no es un directorio normal",
      hint: "Un enlace simbólico o un archivo en {blocked} haría que Noust creara {path} fuera de {shared_dir}. Sustitúyelo por un directorio, o crea tú la ruta compartida.",
    },
    refusing_write_symlink: {
      text: "Se rechaza escribir {env_file}: es un enlace simbólico",
      hint: "Quita el enlace; Noust escribe él mismo el puerto de cada instancia.",
    },
    release: {
      text: "{release} no es una release de {app_path}",
      hint: "Las releases son directorios de {releases_dir} con nombres como 20260925-143012-a1b2c3d, creados por un despliegue.",
    },
    point_instance: {
      text: "No se pudo apuntar la instancia {color} a la release {release_id}",
      hint: "{error}",
    },
    point_workers: {
      text: "No se pudo apuntar {workers_link} a la release {release_id}",
      hint: "{error}",
    },
    release_missing: {
      text: "La release {release_id} no existe",
      hint: "{available}",
    },
  },
  env_file: {
    not_read: {
      text: "Noust no lee {env_file}, así que no cambia nada en él",
      hint: "Tiene que ser un fichero de la cuenta a la que pertenece {directory}, o que esa cuenta pueda leer; no un enlace, y sin otro nombre. Pon ahí un fichero así y prueba otra vez.",
    },
  },
  deploy_commands: {
    pre_flight_checks_failed: {
      text: "Fallaron las comprobaciones previas",
      hint: "Se encontraron estos problemas:\n{details}",
    },
  },
  deploy_hooks: {
    deploy_hooks_declared_applications: {
      text: "Los hooks de despliegue se declaran en {where}, y las aplicaciones {app_type} no los tienen",
      hint: "{reason}. Quítalos{value}, o despliega el proyecto con el tipo que los ejecuta.",
    },
    hook_names_service_application: {
      text: "El hook nombra el servicio {service}, y una aplicación {app_type} no tiene servicios",
      hint: "'service' es para los stacks de Docker Compose. Quítalo para ejecutar el hook en el árbol propio de la aplicación.",
    },
    hook_workdir_directory_inside: {
      text: "El workdir del hook {workdir} no es un directorio dentro de la aplicación",
      hint: "Indica un directorio del repositorio, relativo a su raíz.",
    },
    could_not_run_detail: {
      text: "No se pudo ejecutar el hook {phase} «{command}»: {reason}",
      hint: "{details}\n\n{output}",
    },
    post_could_not_run: {
      text: "No se pudo ejecutar el hook {phase} «{command}»: {reason}",
      hint: "La versión nueva está sirviendo; solo falló el hook. Ejecútalo de nuevo a mano, o arréglalo para el próximo despliegue; su salida está arriba y en el registro del despliegue.\n\n{output}",
    },
    post_exited: {
      text: "El hook {phase} «{command}» terminó con el código {exit_code}",
      hint: "La versión nueva está sirviendo; solo falló el hook. Ejecútalo de nuevo a mano, o arréglalo para el próximo despliegue; su salida está arriba y en el registro del despliegue.\n\n{output}",
    },
    post_timed_out: {
      text: "El hook {phase} «{command}» agotó sus {seconds} segundos",
      hint: "La versión nueva está sirviendo; solo falló el hook. Ejecútalo de nuevo a mano, o arréglalo para el próximo despliegue; su salida está arriba y en el registro del despliegue.\n\n{output}",
    },
    pre_could_not_run: {
      text: "No se pudo ejecutar el hook {phase} «{command}»: {reason}",
      hint: "No se cambió nada: lo que servía antes sigue sirviendo. Arregla el hook o lo que comprueba, y vuelve a desplegar; su salida está arriba y en el registro del despliegue.\n\n{output}",
    },
    pre_exited: {
      text: "El hook {phase} «{command}» terminó con el código {exit_code}",
      hint: "No se cambió nada: lo que servía antes sigue sirviendo. Arregla el hook o lo que comprueba, y vuelve a desplegar; su salida está arriba y en el registro del despliegue.\n\n{output}",
    },
    pre_timed_out: {
      text: "El hook {phase} «{command}» agotó sus {seconds} segundos",
      hint: "No se cambió nada: lo que servía antes sigue sirviendo. Arregla el hook o lo que comprueba, y vuelve a desplegar; su salida está arriba y en el registro del despliegue.\n\n{output}",
    },
  },
  deploy_nextjs: {
    assets_not_copied: {
      text: "No se ha podido poner {source} en {target}, donde lo busca el servidor standalone",
      hint: "Los dos tienen que ser directorios del proyecto en los que la compilación pueda escribir: un enlace que lleve fuera no se sigue.\n\n{output}",
    },
  },
  deploy_release: {
    release_built: {
      text: "No se está compilando ninguna release",
      hint: "El paso de obtención prepara la release; tiene que ejecutarse antes.",
    },
    served_outside: {
      text: "El sitio respondería con ficheros que no son de la aplicación",
      hint: "Esto lleva fuera de ella:\n\n{links}\n\nIncluye los propios ficheros en el repositorio o en la compilación, o guárdalos en shared/ y enlázalos ahí.",
    },
  },
  deploy_site_service: {
    active_release_serve: {
      text: "{domain} no tiene ninguna release activa que servir",
      hint: "Compila una antes: noust update {domain}",
    },
    build_start_names_none: {
      text: "build.start nombra {program}, que no está en ninguna de las herramientas del proyecto, ni en el runtime fijado ni en los directorios del sistema",
      hint: "Instálalo donde el servicio pueda ejecutarlo, o nombra el programa por su ruta en el proyecto (./bin/server).",
    },
    deployer_configured: {
      text: "El despliegue no se ha configurado",
      hint: "Llama a configure(domain=DOMINIO, source=ORIGEN) antes de deploy().",
    },
    runs_blue_green_needs: {
      text: "{domain} funciona en blue/green, que necesita el sitio proxy; esta release usa la plantilla {template}",
      hint: "Un noust.nginx.yaml da al sitio rutas propias, que las dos instancias no pueden compartir. Quítalo, o apaga antes el modo: noust app zero-downtime {domain} off",
    },
    runs_blue_green_serve: {
      text: "{domain} funciona en blue/green, que no puede servir un proyecto desde el subdirectorio {base}",
      hint: "Las dos instancias se ejecutan desde la raíz de su release. Apaga el modo (noust app zero-downtime {domain} off), o mueve el proyecto a la raíz del repositorio.",
    },
  },
  deploy_update: {
    release_layout: {
      text: "{domain} no usa la disposición por releases",
      hint: "Solo una aplicación que compila releases puede compilar una sin servirla: noust app migrate {domain}",
    },
    release_layout_2: {
      text: "{domain} no usa la disposición por releases",
      hint: "Una release solo se puede promover a una aplicación que compila releases.",
    },
  },
  unit_command: {
    program: {
      text: "{directive} tiene que empezar por un programa: {command}",
      hint: "Pon primero el programa, por su nombre (node) o por su ruta (./bin/server). systemd lee un signo delante, como + o @, como una instrucción para él y no como parte de la orden.",
    },
    several: {
      text: "{directive} ejecuta una sola orden, y aquí hay más de una: {command}",
      hint: "Pon las órdenes en un script y ejecútalo (./scripts/run.sh), o entrecomilla el punto y coma si es un argumento del programa.",
    },
    unfinished: {
      text: "{directive} termina dentro de unas comillas o después de una barra invertida: {command}",
      hint: "Cierra todas las comillas y quita la última barra invertida.",
    },
  },
  deployments_api: {
    deployment_record_id: {
      text: "El registro del despliegue no tiene id",
      hint: "Esto no debería pasar con una fila leída del almacén.",
    },
    not_found: {
      text: "No se encuentra el despliegue {deployment_id}",
    },
    not_found_of: {
      text: "No se encuentra el despliegue {deployment_id} de {domain}",
    },
    no_commit: {
      text: "El despliegue {deployment_id} no registró ningún commit que recompilar",
      hint: "Su origen no es un repositorio git. Actualiza la aplicación para volver a compilar su origen.",
    },
  },
  health_gate: {
    command_health_check_needs: {
      text: "Una comprobación de arranque por comando necesita la aplicación en la que se ejecuta",
      hint: "Es un fallo de Noust, no de la comprobación: informa de él.",
    },
  },
  jobs_api: {
    applications_request_updates_most: {
      text: "Son {count} aplicaciones; una petición actualiza como máximo {max_group}",
      hint: "Redúcelo a un proyecto o a un entorno.",
    },
    invalid_job_id: {
      text: "El id de tarea no es válido: {job_id}",
      hint: "Los ids de tarea son hexadecimales, tal como se devolvieron al poner la tarea en cola.",
    },
    not_found: {
      text: "No se encuentra la tarea {job_id}",
    },
    not_found_validated: {
      text: "No se encuentra la tarea {validated}",
    },
    say_applications: {
      text: "Indica qué aplicaciones",
      hint: "Nombra un equipo, un proyecto, un entorno, una etiqueta o los dominios que actualizar.",
    },
    unknown_job_status: {
      text: "Estado de tarea desconocido: {status}",
      hint: "Usa uno de estos: {items}.",
    },
  },
  lifecycle: {
    active_release_restart_under: {
      text: "{domain} no tiene ninguna release activa que reiniciar con los límites nuevos",
      hint: "Compila una antes: noust update {domain}",
    },
    active_release_roll_back: {
      text: "No hay ninguna release activa desde la que volver atrás",
      hint: "Indica la release que quieres activar: noust releases list <dominio>.",
    },
    adopted_site_noust_never: {
      text: "{domain} es un sitio adoptado: Noust nunca elimina sus archivos",
      hint: "Eliminarlo solo hace que Noust lo olvide. Quita tú el directorio si debe desaparecer.",
    },
    applications_deploy_single_commit: {
      text: "Las aplicaciones {app_type} no pueden desplegar un único commit",
      hint: "Actualiza {domain} desde su rama: noust update {domain}",
    },
    branch_pinned_application_follows: {
      text: "{domain} tiene una rama fijada, y una aplicación sigue una rama o tags, no ambas cosas",
      hint: "Quita antes la rama fijada: noust app branch {domain} --unpin",
    },
    commit_names_exactly_deploy: {
      text: "Un commit indica exactamente qué desplegar; un origen o una rama no se aplican",
      hint: "Ejecuta 'noust update {domain} --commit {commit}' o una actualización desde un origen o una rama, no ambas cosas.",
    },
    container_application: {
      text: "{domain} no es una aplicación en contenedor",
    },
    deployed_git_deploy: {
      text: "{domain} no se despliega desde git; no hay {value} que desplegar",
      hint: "Su origen es {fetch_from}. Vuelve a compilarla desde ahí: noust update {domain}",
    },
    deployed_git_tags_follow: {
      text: "{domain} no se despliega desde git, así que no tiene tags que seguir",
      hint: "Solo una aplicación cuyo origen es un repositorio git puede seguir tags.",
    },
    deployed_place_releases: {
      text: "{domain} se despliega en su sitio y no tiene releases",
      hint: "Vuelve a una copia con 'noust rollback {domain}', o pásala a releases con 'noust app migrate {domain}'.",
    },
    deployment_found: {
      text: "No se encuentra el despliegue {deployment_id} de {domain}",
      hint: "Consulta el historial de la aplicación: GET /api/deployments?domain={domain}",
    },
    directory: {
      text: "{named} no es el directorio de {domain}",
      hint: "Su directorio es {app_path}; indica exactamente ese para eliminarlo.",
    },
    follows_tags_branch_pin: {
      text: "{domain} sigue tags ({value}), así que no tiene rama que fijar",
      hint: "Deja antes de seguir tags: noust app follow-tags {domain} --off",
    },
    follows_tags_branch_update: {
      text: "{domain} sigue tags ({pattern}), así que no tiene rama desde la que actualizar",
      hint: "Deja antes de seguir tags: noust app follow-tags {domain} --off. Para desplegar un tag exacto, noust update {domain} --tag TAG.",
    },
    follows_tags_deployed_git: {
      text: "{domain} sigue tags pero no se despliega desde git",
      hint: "Deja de seguirlos: noust app follow-tags {domain} --off",
    },
    git_checkout_deploy: {
      text: "{domain} no es un checkout de git; no hay {value} que desplegar",
      hint: "Una aplicación desplegada desde un directorio o un archivo comprimido se recompila desde su origen: noust update {domain}",
    },
    image_registry_source_fetch: {
      text: "{domain} es una imagen de un registro: no tiene un origen del que obtener el código",
      hint: "Cambia la imagen con: noust app container set {domain} --image REFERENCIA, y actualiza.",
    },
    image_release_longer_server: {
      text: "La imagen de la release {release_id} ya no está en este servidor",
      hint: "Se podó o nunca se compiló aquí: recompila su commit (noust update {domain} --commit COMMIT).",
    },
    keep_releases_images: {
      text: "{domain} no conserva sus releases como imágenes",
    },
    naming_directory_remove_contradicts: {
      text: "Indicar un directorio que eliminar contradice conservar los archivos",
      hint: "Quita --keep-files (remove_files=false en la API) o el directorio.",
    },
    older_deployed: {
      text: "{tag} es anterior a {deployed}, que es lo desplegado",
      hint: "Una actualización nunca retrocede. Para volver a una versión anterior usa 'noust rollback {domain}', que pregunta antes cuando la base de datos cambió; para recompilar un commit exacto, 'noust update {domain} --commit SHA'.",
    },
    recorded_source_build_release: {
      text: "{domain} no tiene un origen registrado desde el que compilar una release",
      hint: "Indica uno explícitamente: noust update {domain} --source <URL de git o ruta>",
    },
    release_built_served: {
      text: "La release {id} se compiló y todavía no ha servido",
      hint: "Cambiar a ella desde aquí se saltaría sus hooks previos al despliegue y sus migraciones. Promuévela en su lugar: noust releases promote {domain} {id}",
    },
    release_exist: {
      text: "La release {release_id} no existe",
      hint: "Releases, de la más reciente a la más antigua: {ids}.",
    },
    release_exist_2: {
      text: "La release {release_id} no existe",
      hint: "Releases en disco, de la más reciente a la más antigua: {ids}.",
    },
    release_oldest_image_nothing: {
      text: "La release {id} es la más antigua con imagen; no hay nada anterior a lo que volver",
      hint: "Las imágenes más antiguas se podaron o nunca existieron. Despliega un commit que sepas que funciona, o restaura una copia de seguridad.",
    },
    release_oldest_nothing_earlier: {
      text: "La release {id} es la más antigua; no hay nada anterior a lo que volver",
      hint: "Las releases más antiguas se podaron o nunca existieron. Despliega un commit que sepas que funciona, o restaura una copia de seguridad.",
    },
    releases_layout_applications_support: {
      text: "{domain} usa la disposición por releases, que las aplicaciones {app_type} no admiten",
      hint: "Actualízala con el tipo con el que se creó.",
    },
    remote_tag_matching: {
      text: "El remoto no tiene ningún tag que coincida con {pattern}",
      hint: "Sube un tag que coincida, o cambia lo que sigue {domain}: noust app follow-tags {domain} PATRÓN",
    },
    runs_docker_containers_unit: {
      text: "{domain} se ejecuta en contenedores de Docker, a los que no llegan los límites de su unidad",
      hint: "Define deploy.resources.limits para cada servicio del archivo compose.",
    },
    runs_docker_containers_unit_2: {
      text: "{domain} se ejecuta en contenedores de Docker, a los que no llega la política de parada de su unidad",
      hint: "Define stop_grace_period para cada servicio del archivo compose.",
    },
    runs_php_fpm_every: {
      text: "{domain} se ejecuta en el PHP-FPM que comparten todas las aplicaciones PHP; no se puede dar una cuota de CPU solo a su pool",
      hint: "Deja fuera el límite de CPU: se aplican su límite de memoria y su límite de tareas (los workers del pool).",
    },
    runs_php_fpm_every_2: {
      text: "{domain} se ejecuta en el PHP-FPM que comparten todas las aplicaciones PHP, que no se detiene con el suyo",
      hint: "process_control_timeout de PHP-FPM es un ajuste del servidor.",
    },
    static_site_nothing_answers: {
      text: "{domain} es un sitio estático; nada responde HTTP por él salvo el servidor web",
      hint: "Su comprobación de arranque es que el directorio que sirve tenga un index.html.",
    },
    static_site_process_own: {
      text: "{domain} es un sitio estático y no tiene un proceso propio: nada suyo puede {purpose}",
      hint: "El servidor web lo sirve directamente desde el disco.",
    },
    tag_names_exactly_deploy: {
      text: "Un tag indica exactamente qué desplegar; un commit, un origen o una rama no se aplican",
      hint: "Ejecuta 'noust update {domain} --tag {tag}' o una actualización desde un commit, un origen o una rama, no ambas cosas.",
    },
    limits_unanswered_back: {
      text: "{domain} no respondió con los límites nuevos; se han puesto los anteriores",
      hint: "{evidence}",
    },
    limits_unanswered_dead: {
      text: "{domain} no respondió con los límites nuevos; se han puesto los anteriores, pero tampoco responde",
      hint: "{evidence}",
    },
    limits_unanswered_restored: {
      text: "{domain} no respondió con los límites nuevos; los anteriores han vuelto a funcionar",
      hint: "{evidence}",
    },
  },
  migrate: {
    applications_use_release_layout: {
      text: "Las aplicaciones {value} todavía no pueden usar la disposición por releases",
      hint: "{domain} sigue actualizándose en su sitio, que es lo que ha hecho siempre.",
    },
    directory: {
      text: "{root} no es un directorio",
      hint: "Actualiza la aplicación antes de migrarla.",
    },
    git_list_untracked: {
      text: "git no pudo listar lo que no está bajo seguimiento en {root}",
      hint: "{value}\nIndica en su lugar las rutas que conservar con --persist.",
    },
    held_before_migration_after: {
      text: "{root} contenía {before} antes de la migración y {after} después",
      hint: "Cada archivo debe seguir ahí, en la release o en shared/. Se deshizo la migración.",
    },
    inside: {
      text: "{path} está dentro de {other}",
      hint: "Indica solo la externa; todo lo que hay bajo ella se mueve con ella.",
    },
    keep_shared_symlink_file: {
      text: "No se puede conservar {path} en shared/: {value} es un enlace simbólico o un archivo",
      hint: "Solo los directorios y archivos reales se mueven a shared/. Resuelve el enlace o deja la ruta fuera de --persist.",
    },
    link_into_release: {
      text: "No se pudo enlazar {items} en la release {name}",
      hint: "Todavía hay algo en la release donde debe ir el enlace.",
    },
    move_shared_symlink: {
      text: "No se puede mover {path} a shared/: {value} es un enlace simbólico",
      hint: "No se movió nada. Planifica de nuevo.",
    },
    move_something_already: {
      text: "No se puede mover {source} a {destination}: ya hay algo ahí",
      hint: "No se sobrescribió nada. Aparta lo que hay y vuelve a intentarlo.",
    },
    need_persist: {
      text: "{raw} no necesita --persist",
      hint: "Noust lo conserva en la raíz de la aplicación, junto a releases/.",
    },
    need_persist_2: {
      text: "{raw} no necesita --persist",
      hint: "El .env siempre se mueve a shared/, y cada release lo enlaza.",
    },
    plan: {
      text: "El plan es de {domain} en {app_path}, no de {domain2} en {root}",
      hint: "Planifica de nuevo y migra con el plan nuevo.",
    },
    pointed_release_already: {
      text: "{value} ya apuntaba a una release",
      hint: "Una aplicación en su sitio no tiene ninguna. Revisa el directorio a mano.",
    },
    release_layout_already: {
      text: "{domain} ya usa la disposición por releases",
      hint: "No hay nada que migrar. Consulta sus releases con: noust releases list {domain}",
    },
    sqlite_database_outside_paths: {
      text: "Bases de datos SQLite fuera de las rutas indicadas con --persist: {items}",
      hint: "Una base de datos que queda en la primera release no está en la siguiente: el próximo despliegue empezaría con una base de datos vacía. Indica cada una, o el directorio que la contiene, también: {items2}",
    },
    failed_undone: {
      text: "La migración de {domain} falló y se deshizo: {error}",
      hint: "{journal}",
    },
    gate_failed_back: {
      text: "{domain} no superó su comprobación de arranque con la disposición por releases; se volvió a la disposición en su sitio",
      hint: "{evidence}",
    },
  },
  fail2ban: {
    installing_failed: {
      text: "Falló la instalación: {items}",
    },
    lift_failed: {
      text: "fail2ban no levantó el bloqueo de {ip} en {name}",
    },
    logs_not_read: {
      text: "fail2ban no leyó los registros de los sitios nuevos",
    },
    no_nginx_filter: {
      text: "Este fail2ban no tiene filtro para nginx",
      hint: "Faltan: {items}. Actualiza fail2ban.",
    },
    no_such_jail: {
      text: "No existe el jail de fail2ban {jail}",
      hint: "Jails: {value}.",
    },
    not_banned: {
      text: "{ip} no está bloqueada por ningún jail",
    },
    not_running: {
      text: "fail2ban no está en marcha",
    },
    jail_refused_back: {
      text: "fail2ban no aceptó el jail sshd ({argv}), así que se devolvió {jail} a como estaba",
    },
    needs_epel: {
      text: "En este sistema fail2ban viene de EPEL",
      hint: "EPEL es un repositorio de terceros mantenido por Fedora. Confirma que se puede activar para instalar fail2ban desde él.",
    },
    never_answered_back: {
      text: "fail2ban nunca respondió después de iniciarse, así que se devolvió {jail} a como estaba",
      hint: "Mira por qué no arrancó: journalctl -u fail2ban",
    },
    no_ban_action_back: {
      text: "fail2ban dejó el jail sshd sin acción de bloqueo, así que se devolvió {jail} a como estaba",
    },
    web_jails_refused_back: {
      text: "fail2ban no aceptó los jails de nginx ({argv}), así que se devolvió {jail} a como estaba",
    },
    web_no_ban_action_back: {
      text: "fail2ban dejó un jail de nginx sin acción de bloqueo, así que se devolvió {jail} a como estaba",
    },
  },
  risks: {
    acceptance_end_future: {
      text: "La aceptación debe terminar en el futuro",
    },
    reason_most_characters: {
      text: "El motivo tiene como máximo {high} caracteres",
    },
    risk_accepted_days_most: {
      text: "Un riesgo se acepta como máximo durante {max_accept_days} días; vuelve a aceptarlo entonces",
    },
    say_why_risk_acceptable: {
      text: "Explica por qué el riesgo es aceptable, en {low} a {high} caracteres",
    },
  },
  ssh_keys: {
    key_damaged_key_base64: {
      text: "La clave pública está dañada: su parte codificada no es base64 válido",
    },
    public_key_damaged: {
      text: "La clave pública está dañada",
      hint: "Su clave no contiene el tipo que declara la línea; copia la línea de nuevo.",
    },
    public_key_line_openssh: {
      text: "La clave pública no es una línea de una clave pública de OpenSSH",
      hint: "Pega todo el contenido de tu archivo .pub, en una sola línea.",
    },
    public_key_type_noust: {
      text: "El tipo de la clave pública no es uno de los que Noust añade",
      hint: "Usa una clave ed25519 (ssh-keygen -t ed25519), o ECDSA o RSA de al menos {min_rsa_bits} bits. Aquí no se admiten opciones como from= o command=.",
    },
    rsa_key_bits_too: {
      text: "La clave RSA tiene {bits} bits, que es demasiado poco",
      hint: "Usa al menos {min_rsa_bits} bits, o una clave ed25519.",
    },
  },
  backup: {
    hold_readable_archive: {
      text: "{name} no contiene un archivo legible: {message}",
      hint: "{details}",
    },
    readable_manifest: {
      text: "{name} no tiene un manifiesto legible: {exc}",
    },
  },
  backup_collection: {
    central_says_copies_server: {
      text: "Solo una central dice qué copias de este servidor guarda",
      hint: "Haz esta llamada con el token de flota que una central tiene para este servidor.",
    },
    file_went_away_changed: {
      text: "El archivo desapareció o cambió desde que se listó",
    },
    server_lets_copy_leave: {
      text: "Este servidor solo deja salir una copia cifrada, y esta no lo está",
      hint: "El control backup_encryption lo rechaza: un marco que has activado lo pide, o backup.encryption está en required. Cifra las copias aquí: noust backup encryption enable, y después noust backup encryption seal-existing.",
    },
    server_lists_such_copy: {
      text: "Este servidor no lista ningún archivo de copia así",
    },
    unknown_kind_copy: {
      text: "Tipo de copia desconocido: {unknown}",
      hint: "Los tipos son: {items}.",
    },
  },
  backup_collection_store: {
    central_say_holds_copies: {
      text: "Una central puede decir que guarda como máximo {max_held} copias de un servidor",
    },
    copy: {
      text: "No es una copia: {kind} {item_id}",
      hint: "Una copia se nombra por su tipo y el identificador que dio la lista.",
    },
    invalid_central_name: {
      text: "El nombre de la central no es válido: {value}",
      hint: "Una central se nombra como su token de flota: letras minúsculas, dígitos y '-'.",
    },
    sha_256: {
      text: "No es un SHA-256: {sha256}",
      hint: "Son 64 dígitos hexadecimales.",
    },
  },
  backup_destination_files: {
    checksum_mismatch_after_downloading: {
      text: "La suma de comprobación no coincide tras descargar {name} de {destination_name}",
      hint: "El archivo descargado no coincide con el resumen registrado al enviarlo. Restaurarlo restauraría datos dañados. No se restauró nada.",
    },
    download_produce_file: {
      text: "La descarga de {name} no produjo ningún archivo en {destination}",
    },
    failed_download: {
      text: "No se pudo descargar {name} de {destination_name}",
      hint: "{value}",
    },
    failed_remove_destination: {
      text: "No se pudo quitar {victim} del destino",
      hint: "{value}",
    },
    failed_upload: {
      text: "No se pudo subir {name} a {destination_name}",
      hint: "{value}",
    },
    invalid_file_name: {
      text: "El nombre de archivo no es válido: {name}",
      hint: "Un volcado se nombra solo por su nombre de archivo.",
    },
    invalid_file_name_2: {
      text: "El nombre de archivo no es válido: {name}",
      hint: "Un archivo se nombra solo por su nombre.",
    },
    invalid_folder_destination: {
      text: "La carpeta del destino no es válida: {folder}",
      hint: "Una carpeta se compone de nombres con letras, dígitos, '_', '$', '-' y '.' (nunca al principio).",
    },
    is_not_on: {
      text: "{name} no está en {destination_name}",
      hint: "Se buscó en {target_dir}.",
    },
    metadata_downloaded_describes_another: {
      text: "Los metadatos descargados para {name} describen otro archivo",
      hint: "Nombra {value}. No se restauró nada.",
    },
    metadata_json_object: {
      text: "Los metadatos de {name} no son un objeto JSON",
    },
    read_metadata: {
      text: "No se pudieron leer los metadatos en {target_dir}",
      hint: "{value}",
    },
    read_metadata_2: {
      text: "No se pudieron leer los metadatos de {name}",
      hint: "{value}",
    },
    send_file: {
      text: "No se puede enviar {local}: no es un archivo",
    },
    size_mismatch_after_downloading: {
      text: "El tamaño no coincide tras descargar {name}",
      hint: "El destino guarda {expected} bytes.",
    },
    size_mismatch_after_uploading: {
      text: "El tamaño no coincide tras subir {name}",
      hint: "Se enviaron {count} bytes; el destino informa de {size}.",
    },
    upload_reach_destination: {
      text: "La subida de {name} no llegó al destino",
      hint: "No aparecía en él justo después de copiarse.",
    },
    uploaded_verified_retention_applied: {
      text: "{name} se subió a {destination_name} y se verificó, pero no se pudo aplicar allí la retención",
      hint: "{value}",
    },
  },
  backup_destinations: {
    backup_archive_found: {
      text: "No se encuentra el archivo de copia: {archive_path}",
    },
    backup_destination_already_exists: {
      text: "El destino de copias ya existe: {validated_name}",
    },
    backup_destination_changed_reached: {
      text: "El destino de copias {name} no se cambió: no se pudo llegar a él con los ajustes nuevos",
      hint: "{value}",
    },
    backup_destination_encrypted: {
      text: "El destino de copias {name} no está cifrado",
      hint: "No hay ninguna clave de cifrado que mostrar.",
    },
    backup_destination_encrypted_backups: {
      text: "El destino de copias {name} está cifrado: las copias ya enviadas solo se pueden leer con su clave",
      hint: "Quitarlo elimina la única copia que Noust tiene de esa clave. Ejecuta 'noust backup destination show-key {name2}', guarda lo que imprime y quítalo después confirmando que la clave se guardó (key_saved=true en la API).",
    },
    backup_destination_marked_encrypted: {
      text: "El destino de copias {name} está marcado como cifrado pero no tiene clave de cifrado",
      hint: "Créalo de nuevo, o desactiva el cifrado: un remoto crypt sin contraseña no se puede usar.",
    },
    backup_destination_saved_reached: {
      text: "El destino de copias {validated_name} no se guardó: no se pudo llegar a él",
      hint: "{value}",
    },
    backup_destination_used_schedule: {
      text: "El destino de copias {name} lo usan {count} programaciones: {items}",
      hint: "Usa --force para quitarlo y retirar la referencia de esas programaciones.",
    },
    backup_metadata_found: {
      text: "No se encuentran los metadatos de la copia: {metadata_path}",
    },
    backup_says_belongs: {
      text: "La copia {backup_id} de {destination_name} dice que pertenece a {recorded_domain}, no a {app_name}",
      hint: "Una copia se restaura desde la carpeta de la aplicación de la que se tomó, y sus metadatos deciden adónde va una restauración sin destino, así que los dos deben coincidir. No se restauró nada.",
    },
    checksum_mismatch_after_downloading: {
      text: "La suma de comprobación no coincide tras descargar {backup_id} de {destination_name}",
      hint: "El archivo descargado no coincide con la suma registrada al crearlo. Restaurarlo restauraría datos dañados.",
    },
    determine_application_belongs_pass: {
      text: "No se puede determinar a qué aplicación pertenece {validated_id}; indica app_name.",
    },
    download_produce_file: {
      text: "La descarga de {name} no produjo ningún archivo en {destination_path}",
    },
    downloaded_metadata_incomplete: {
      text: "Los metadatos descargados de {backup_id} están incompletos",
      hint: "{exc}",
    },
    downloaded_metadata_json_object: {
      text: "Los metadatos descargados de {backup_id} no son un objeto JSON",
    },
    downloaded_metadata_unreadable: {
      text: "Los metadatos descargados de {backup_id} no se pueden leer",
      hint: "{exc}",
    },
    encrypted_backups_leave_server: {
      text: "{name} no está cifrado, y las copias solo salen de este servidor cifradas",
      hint: "El control backup_encryption rechaza las subidas sin cifrar: un marco que has activado lo pide, o backup.encryption está en required. Cífralo: noust backup destination update {name} --encrypt, y guarda su clave: noust backup destination show-key {name}.",
    },
    encryption_key_given_destination: {
      text: "Se dio una clave de cifrado para un destino que no está cifrado",
      hint: "Añádela con el cifrado activado (--encrypt) para usar una clave existente.",
    },
    encryption_key_json_object: {
      text: "La clave de cifrado debe ser un objeto JSON",
    },
    encryption_key_password: {
      text: "La clave de cifrado no tiene password",
      hint: "Hacen falta las dos frases de paso que imprimió 'noust backup destination show-key'.",
    },
    encryption_key_password2: {
      text: "La clave de cifrado no tiene password2",
      hint: "Hacen falta las dos frases de paso que imprimió 'noust backup destination show-key': password2 es la sal, y sin ella nada se descifra.",
    },
    encryption_key_valid_json: {
      text: "La clave de cifrado no es JSON válido",
      hint: "{exc}",
    },
    encryption_keys_missing: {
      text: "Faltan las claves de cifrado de {name}",
      hint: "El destino está marcado como cifrado pero no se encontraron sus claves; las copias escritas en él no se pueden descifrar sin ellas.",
    },
    enough_space_download: {
      text: "No hay espacio suficiente para descargar {archive_name}",
      hint: "El archivo ocupa {size} bytes y {staging_dir} tiene {free} bytes libres (más {staging_headroom} bytes de reserva). Libera antes algo de espacio ahí; no se descargó nada.",
    },
    failed_remove_destination_during: {
      text: "No se pudo quitar {backup_id}{suffix} del destino durante la retención",
      hint: "{value}",
    },
    found_destination: {
      text: "No se encontró {archive_name} en el destino",
      hint: "Se buscó en {target_dir}. Mira lo que hay con 'noust backup remote-list'.",
    },
    hash_mismatch_after_uploading: {
      text: "El hash no coincide tras subir {name}",
      hint: "{hash_name} difiere entre el archivo local y el destino.",
    },
    invalid_application_name: {
      text: "El nombre de la aplicación no es válido: {app_name}",
      hint: "El nombre de una aplicación es un único segmento de ruta: letras, dígitos, '.', '_' y '-'.",
    },
    invalid_backup_destination_name: {
      text: "El nombre del destino de copias no es válido: {name}",
      hint: "Usa de 1 a 32 caracteres: letras minúsculas, dígitos y '-', empezando por una letra o un dígito. El nombre también pasa a ser el de un remoto de rclone.",
    },
    list: {
      text: "No se pudo listar {target_dir}",
      hint: "{value}",
    },
    metadata_downloaded_describes_another: {
      text: "Los metadatos descargados como {metadata_name} describen otra copia",
      hint: "Nombra {value}. No se restauró nada.",
    },
    missing_required_field_backend: {
      text: "Falta el campo obligatorio {key} del backend {backend}",
      hint: "{value}",
    },
    must_be_not: {
      text: "{label} debe ser {items}, no {raw}",
      hint: "{value}",
    },
    name_bucket_destination_writes: {
      text: "Indica el bucket en el que escribe este destino",
      hint: "La carpeta de un almacén de objetos empieza por su bucket: --field path=BUCKET/noust-backups. Noust no crea buckets.",
    },
    rclone_obscure_password: {
      text: "rclone no pudo ofuscar una contraseña",
      hint: "{value}",
    },
    rclone_required_backup_destinations: {
      text: "Los destinos de copias necesitan rclone",
      hint: "{value}",
    },
    rclone_returned_invalid_json: {
      text: "rclone devolvió un JSON no válido al listar {target_dir}",
      hint: "{exc}",
    },
    reach_backup_destination: {
      text: "No se pudo llegar al destino de copias {name}",
      hint: "{value}",
    },
    reach_backup_destination_2: {
      text: "No se pudo llegar al destino de copias {name}",
      hint: "{said}",
    },
    reach_backup_destination_bucket: {
      text: "No se pudo llegar al destino de copias {name}: el bucket {bucket} no existe",
      hint: "{value}",
    },
    read_backup_metadata: {
      text: "No se pudieron leer los metadatos de copia en {target_dir}",
      hint: "{value}",
    },
    read_encryption_key: {
      text: "No se pudo leer una clave de cifrado",
      hint: "Da lo que imprimió 'noust backup destination show-key NOMBRE': sus líneas 'password:' y 'password2:', su salida --json, o las dos frases de paso en dos líneas.",
    },
    read_verify_upload: {
      text: "No se pudo leer {local_file} para verificar su subida",
      hint: "{exc}. Puede que la copia local se borrara mientras se enviaba.",
    },
    refusing_backup_destination_host: {
      text: "Se rechaza el host del destino de copias {host}: {exc}",
      hint: "{details}",
    },
    size_mismatch_after_uploading: {
      text: "El tamaño no coincide tras subir {name}",
      hint: "El archivo local tiene {local_size} bytes; el destino informa de {remote_size}.",
    },
    such_backup_destination: {
      text: "No existe el destino de copias {name}",
      hint: "Ejecuta 'noust backup destination list' para ver los destinos que Noust conoce.",
    },
    unknown_backup_destination_backend: {
      text: "Backend de destino de copias desconocido: {backend}",
      hint: "Usa uno de estos: {items}.",
    },
    unknown_field_backend: {
      text: "Campos desconocidos para el backend {backend}: {items}",
      hint: "Campos válidos: {items2}.",
    },
    uploaded_verified_retention_applied: {
      text: "{id} se subió a {destination_name} y se verificó, pero no se pudo aplicar allí la retención",
      hint: "{value}",
    },
    valid_b2_bucket_6: {
      text: "{label} no es válido: un bucket de B2 tiene de 6 a 50 caracteres",
    },
    valid_b2_bucket_uses: {
      text: "{label} no es válido: un bucket de B2 usa letras, dígitos y guiones",
    },
    valid_b2_reserves_names: {
      text: "{label} no es válido: B2 reserva los nombres que empiezan por b2-",
    },
    valid_bucket_name_3: {
      text: "{label} no es válido: el nombre de un bucket tiene de 3 a 63 caracteres",
    },
    valid_bucket_name_ip: {
      text: "{label} no es válido: el nombre de un bucket no es una dirección IP",
    },
    valid_bucket_name_starts: {
      text: "{label} no es válido: el nombre de un bucket empieza y termina por una letra o un dígito",
    },
    valid_bucket_name_two: {
      text: "{label} no es válido: el nombre de un bucket no tiene dos puntos seguidos",
    },
    valid_bucket_name_uses: {
      text: "{label} no es válido: el nombre de un bucket usa letras minúsculas, dígitos, guiones y {value}",
    },
    valid_container_3_63: {
      text: "{label} no es válido: un contenedor tiene de 3 a 63 caracteres",
    },
    valid_container_name_uses: {
      text: "{label} no es válido: el nombre de un contenedor usa letras minúsculas, dígitos y guiones sueltos, y empieza y termina por una letra o un dígito",
    },
    gave_up_after: {
      text: "Noust lo ha intentado {count} veces en {span} y se ha rendido.",
    },
    unreachable: {
      text: "El destino de copias {name} no respondió",
      hint: "Comprueba la dirección, las credenciales y los permisos del destino; lo que hay debajo es de rclone, tal cual.",
    },
  },
  backup_encryption: {
    backups_sealed_server: {
      text: "Las copias no están selladas en este servidor",
      hint: "Activa antes el sellado: noust backup encryption enable, o POST /api/backups/encryption/enable.",
    },
  },
  backup_failures: {
    backup_failure_found: {
      text: "No se encuentra el fallo de copia: {failure_id}",
    },
  },
  backup_files: {
    backups_sealed_key_missing: {
      text: "Las copias deben sellarse pero falta la clave",
      hint: "El secreto {key_prefix}/{key_id} ya no está. Deja de sellar (noust backup encryption disable) o crea una clave nueva (noust backup encryption rotate); la copia quedó como estaba.",
    },
    backups_sealed_key_rotate: {
      text: "Las copias no están selladas: no hay ninguna clave que rotar",
      hint: "Activa antes el sellado: noust backup encryption enable.",
    },
    id_key: {
      text: "{key_id} no es el id de una clave",
      hint: "El id de una clave son ocho dígitos hexadecimales en minúscula, tal como lo nombra el error de una copia que no se abre.",
    },
    key_current: {
      text: "Ninguna clave es la vigente",
      hint: "Sella antes las copias: noust backup encryption enable.",
    },
    open: {
      text: "{name} no se abre",
      hint: "{value}",
    },
    seal: {
      text: "No se pudo sellar {name}",
      hint: "{value}. La copia quedó como estaba.",
    },
    sealed_server_hold_key: {
      text: "{name} está sellada y este servidor no tiene su clave",
      hint: "Se selló con la clave {value}. Devuelve la clave con 'noust backup encryption import-key {value2}' (el valor que imprimió 'noust backup encryption show-key' cuando se creó, guardado en otro sitio), o restaura desde una copia que no esté sellada.",
    },
    server_already_holds_key: {
      text: "Este servidor ya tiene una clave {key_id} con otro valor",
      hint: "No se sustituyó nada. Comprueba el id y el valor que guardaste.",
    },
    server_holds_such_key: {
      text: "Este servidor no tiene esa clave",
      hint: "Lista las claves que tiene con: noust backup encryption status.",
    },
    too_short_key: {
      text: "Eso es demasiado corto para ser una clave",
      hint: "Las claves tienen {passphrase_length} caracteres; esto tiene {count}.",
    },
  },
  archive_room: {
    does_not_fit: {
      text: "El archivo no cabe: en {name} necesita más de los {room} bytes libres que tiene su destino",
      hint: "Noust deja libre una parte de ese sistema de archivos y se detiene antes de llenarlo. No se escribe nada más; libera espacio ahí y vuelve a intentarlo.",
    },
  },
  backup_manager: {
    already_backup_directory: {
      text: "{source} ya es el directorio de copias",
      hint: "Pasa el directorio en el que se escribieron las copias por error.",
    },
    application_found: {
      text: "No se encuentra la aplicación {domain}",
      hint: "No hay nada que copiar en {app_path}.",
    },
    application_name_reserved_inside: {
      text: "El nombre de aplicación '{app_name}' está reservado dentro de un archivo de copia",
      hint: "Cambia el nombre del despliegue; este nombre choca con el contenido del archivo.",
    },
    archive_corrupted: {
      text: "El archivo está dañado: {exc}",
    },
    archive_restored: {
      text: "El archivo no se puede restaurar: {exc}",
      hint: "Una restauración también lo rechazaría.",
    },
    archive_say_application_belongs: {
      text: "Este archivo no dice a qué aplicación pertenece",
      hint: "Indica --target-domain para restaurarlo explícitamente.",
    },
    backup_archive_contain_single: {
      text: "El archivo de copia no contiene un único directorio de aplicación",
      hint: "Se encontró: {value}.",
    },
    backup_archive_found: {
      text: "No se encuentra el archivo de copia: {archive}",
      hint: "Indica la ruta de un .tar.gz escrito por 'noust backup create'.",
    },
    backup_checksum_mismatch: {
      text: "La suma de comprobación de la copia no coincide: {name}",
      hint: "El archivo no coincide con la suma registrada al crearlo. Restaurarlo restauraría datos dañados.",
    },
    backup_claims_carry: {
      text: "La copia declara un {label} que no contiene: {relative}",
      hint: "El archivo está incompleto; no te fíes de él como copia.",
    },
    backup_contains_databases_database: {
      text: "Esta copia contiene bases de datos pero los gestores de bases de datos no están disponibles",
      hint: "{exc}. Instala los extras de bases de datos antes de restaurar.",
    },
    backup_describes_database_version: {
      text: "La copia describe una base de datos que esta versión no puede restaurar",
      hint: "Entrada: {entry}. Restáurala con la versión que la tomó.",
    },
    backup_entry_points_outside: {
      text: "La entrada de la copia para {label} apunta fuera del archivo",
      hint: "{exc}",
    },
    backup_file_found: {
      text: "No se encuentra el archivo de copia: {backup_file}",
      hint: "Los metadatos están, pero el archivo no.",
    },
    backup_file_found_2: {
      text: "No se encuentra el archivo de copia: {archive}",
      hint: "Los metadatos están, pero el archivo no.",
    },
    backup_file_found_3: {
      text: "No se encuentra el archivo de copia: {archive}",
    },
    backup_found: {
      text: "No se encuentra la copia: {backup_id}",
      hint: "Ejecuta 'noust backup list' para ver las copias que Noust conoce.",
    },
    backup_holds_copy_database: {
      text: "La copia {backup_id} no contiene ninguna copia de una base de datos del stack",
      hint: "Solo la contiene una copia tomada antes de actualizar una aplicación de Docker Compose, o con --include-databases. 'noust backup list' muestra las demás.",
    },
    backup_lists_found: {
      text: "La copia lista un {label} que no se encuentra",
      hint: "Ubicación registrada: {value}.",
    },
    backup_manifest_object: {
      text: "El manifiesto de la copia no es un objeto",
      hint: "Noust no escribió el archivo.",
    },
    backup_manifest_unreadable: {
      text: "El manifiesto de la copia no se puede leer",
      hint: "{exc}. El archivo está dañado o no lo escribió Noust.",
    },
    backup_names_application_root: {
      text: "La copia nombra una raíz de aplicación fuera del archivo: {name}",
      hint: "{exc}",
    },
    create_restore_workspace_beside: {
      text: "No se pudo crear un espacio de restauración junto a {app_path}",
      hint: "{exc}. Libera espacio o arregla los permisos bajo {parent}.",
    },
    database_backup_requested_database: {
      text: "Se pidió una copia de bases de datos pero los gestores de bases de datos no están disponibles",
      hint: "{exc}. Instala los extras de bases de datos o quita --include-databases.",
    },
    database_name_unusable: {
      text: "La copia nombra una base de datos cuyo nombre no es válido: {database}",
      hint: "No se ha cambiado nada. El archivo se ha alterado o no lo escribió Noust.",
    },
    database_not_own: {
      text: "La copia escribiría en la base de datos {database} de {engine}, que no consta como de {domain}",
      hint: "No se ha cambiado nada. Si es de la aplicación, enlázala antes con 'noust db link'; si quedó de una restauración anterior, bórrala. Después, vuelve a restaurar.",
    },
    directory: {
      text: "No es un directorio: {source}",
      hint: "Pasa el directorio que contiene los directorios de copia <app>/ mal colocados.",
    },
    dump_reach_backup_archive: {
      text: "El volcado de '{name}' no llegó al archivo de copia",
      hint: "{engine} informó de que fue bien pero {target} no existe.",
    },
    failed_back_up_database: {
      text: "No se pudo copiar la base de datos {engine} '{name}'",
      hint: "{exc}",
    },
    failed_create_backup_archive: {
      text: "No se pudo crear el archivo de copia de {app_name}",
      hint: "{exc}",
    },
    failed_create_backup_directory: {
      text: "No se pudo crear el directorio de copias: {backup_dir}",
      hint: "{exc}. Noust debe ejecutarse como root.",
    },
    failed_create_backup_directory_2: {
      text: "No se pudo crear el directorio de copias: {app_backup_dir}",
      hint: "{exc}",
    },
    failed_restore_database: {
      text: "No se pudo restaurar la base de datos {engine} '{name}' desde {name2}",
      hint: "{exc}",
    },
    failed_restore_docker_volume: {
      text: "No se pudo restaurar el volumen de Docker: {volume}",
      hint: "{stderr}",
    },
    failed_restore_files_into: {
      text: "No se pudieron restaurar los archivos en {app_path}",
      hint: "{exc}",
    },
    failed_store_backup_archive: {
      text: "No se pudo guardar el archivo de copia: {backup_file}",
      hint: "{exc}",
    },
    failed_write_backup_metadata: {
      text: "No se pudieron escribir los metadatos de la copia: {metadata_file}",
      hint: "{exc}",
    },
    installed_back_up: {
      text: "{engine} no está instalado, no se puede copiar '{name}'",
      hint: "Instala {engine} o haz la copia sin --include-databases.",
    },
    manager_available_database_engine: {
      text: "No hay gestor disponible para el motor de bases de datos: {engine}",
      hint: "{value}",
    },
    per_schema_dumps_placed: {
      text: "Los volcados por esquema no se pueden colocar dentro de una copia autocontenida",
      hint: "Copia la base de datos entera, o vuelca el esquema por separado con pg_dump --schema.",
    },
    put_back_databases: {
      text: "No se pueden devolver las bases de datos de {domain}: {message}",
      hint: "Las bases de datos se restauran con el archivo compose del stack, que el árbol restaurado debe tener.",
    },
    read: {
      text: "No se puede leer {file_path}",
      hint: "{exc}",
    },
    read_2: {
      text: "No se puede leer {name}",
      hint: "{exc}. El archivo está dañado o no lo escribió Noust.",
    },
    read_application_record: {
      text: "No se pudo leer el registro de la aplicación {domain}",
      hint: "{exc}",
    },
    refusing_restore: {
      text: "Se rechaza restaurar {name}",
      hint: "{exc}",
    },
    refusing_restore_over_current: {
      text: "Se rechaza restaurar sobre {app_path}: antes no se pudo apartar una copia del estado actual",
      hint: "{exc}. Libera espacio o arregla los permisos bajo {parent}, o aparta tú {app_path} y restaura de nuevo.",
    },
    restore_into: {
      text: "No se puede restaurar en {domain}",
      hint: "{exc}. El dominio de destino no da un nombre de directorio utilizable.",
    },
    restoring_database_needs_application: {
      text: "Restaurar la base de datos de {domain} necesita la aplicación detenida",
      hint: "El volcado sustituye lo que contiene la base de datos, bajo una aplicación que seguiría escribiendo en ella. Una restauración detiene la aplicación por sí misma; si se pidió que no lo hiciera, detenla antes: noust stop {domain}",
    },
    unpacking_needs_about_bytes: {
      text: "Descomprimir {backup_id} necesita unos {declared} bytes en {workspace} y solo hay {free} libres",
      hint: "Libera espacio, o apunta TMPDIR a un sistema de archivos mayor.",
    },
    volume_name_unusable: {
      text: "La copia nombra un volumen de Docker cuyo nombre no es válido: {volume}",
      hint: "No se ha cambiado nada. El archivo se ha alterado o no lo escribió Noust.",
    },
    volume_not_own: {
      text: "La copia escribiría en el volumen de Docker {volume}, que no es de {domain}",
      hint: "No se ha cambiado nada. Si es de la aplicación, decláralo en su archivo de Compose y despliégala; si quedó de una restauración anterior, bórralo. Después, vuelve a restaurar.",
    },
    write_metadata_after_sealing: {
      text: "No se pudieron escribir los metadatos de {id} tras sellarla",
      hint: "{exc}. Vuelve a sellar las copias existentes: lo repara.",
    },
  },
  backup_priority: {
    backup_io_class: {
      text: "backup.io_class debe ser uno de estos: {items}",
      hint: "Es {io_class}. Cámbialo con: noust config set backup.io_class idle",
    },
    whole_number: {
      text: "{key} debe ser un número entero de {low} a {high}",
      hint: "Es {value}. Cámbialo con: noust config set {key} VALOR",
    },
  },
  backup_records: {
    policy_stored: {
      text: "No se puede guardar una política {scope} para {db_name}",
      hint: "Solo se guarda bajo {all_databases} una política que cubra todas las bases de datos, y siempre lo es.",
    },
  },
  backup_return: {
    bundle_noust_own_state: {
      text: "{file_name} no es un paquete del estado propio de Noust",
    },
    bundle_noust_own_state_2: {
      text: "{file_name} no es un paquete del estado propio de Noust: {exc}",
      hint: "No se puso nada en la carpeta de los paquetes.",
    },
    copy_application_data_needs: {
      text: "Una copia de los datos de una aplicación necesita los metadatos que dicen qué es",
      hint: "La central guarda el archivo sin su complemento, así que no se sabe qué contiene ni adónde va. No se restauró nada.",
    },
    data: {
      text: "{file_name} son los datos de {domain}, no de {wanted}",
      hint: "Restáuralo en la aplicación a la que pertenece.",
    },
    metadata_match_mac_nothing: {
      text: "Los metadatos de {file_name} no coinciden con su MAC; no se restauró nada",
    },
    metadata_read: {
      text: "Los metadatos de {file_name} no se pueden leer: {exc}",
      hint: "No se restauró nada.",
    },
    say_application_backup_goes: {
      text: "Indica en qué aplicación vuelve la copia",
      hint: "La copia no nombra ninguna: da su dominio.",
    },
    say_database_dump_loaded: {
      text: "Indica en qué base de datos se carga el volcado",
      hint: "La copia no nombra ni su motor ni su base de datos: dalos.",
    },
    server_already_bundle_called: {
      text: "Este servidor ya tiene un paquete llamado {file_name}",
      hint: "No se sustituyó nada.",
    },
    unknown_kind_copy: {
      text: "Tipo de copia desconocido: {kind}",
    },
  },
  backup_returns: {
    chunk_most_bytes: {
      text: "Aquí un fragmento puede tener como máximo {chunk_bytes} bytes",
      hint: "Divide el archivo.",
    },
    copy_finished_arriving: {
      text: "La copia no ha terminado de llegar",
      hint: "Han llegado {received} de {size} bytes. Envía el resto y completa la subida.",
    },
  },
  backup_scheduler: {
    backup_schedule_empty_too: {
      text: "La programación de copias está vacía o es demasiado larga",
      hint: "Usa un alias ({items}) o una expresión de calendario.",
    },
    backup_taken_sent: {
      text: "La copia de {domain} se hizo pero no se pudo enviar a: {items}",
      hint: "Se conservó la copia local.\n{items2}",
    },
    timer_is_anothers: {
      text: "{name}, el temporizador que haría las copias de {domain}, se llama igual que otro temporizador de copias de este servidor",
      hint: "Cada temporizador se llama como lo que copia, y estos dos coinciden. No se ha cambiado nada. Puedes seguir haciendo copias de {domain} a mano.",
    },
    exists_database_backup_timer: {
      text: "{name} existe y no es un temporizador de copias de bases de datos",
      hint: "Otro temporizador ya tiene este nombre; quítalo o cambia el nombre de la aplicación que lo posee antes de programar esta base de datos.",
    },
    exists_timer_noust_wrote: {
      text: "{name} existe y no es un temporizador que Noust escribió para {what}",
      hint: "Otro temporizador ya tiene este nombre; quítalo o cambia el nombre de la aplicación que lo posee antes de programar esto.",
    },
    failed_enable_timer_timer: {
      text: "No se pudo activar el temporizador: {timer_name}.timer",
      hint: "{value}",
    },
    failed_enable_timer_timer_2: {
      text: "No se pudo activar el temporizador: {unit}.timer",
      hint: "{value}",
    },
    failed_render_systemd_template: {
      text: "No se pudo generar la plantilla de systemd: {template_name}",
      hint: "{exc}. Puede que la instalación de Noust esté incompleta.",
    },
    failed_write_unit_file: {
      text: "No se pudo escribir el archivo de unidad: {path}",
      hint: "{exc}. Noust debe ejecutarse como root para gestionar unidades de systemd.",
    },
    invalid_backup_schedule: {
      text: "La programación de copias no es válida: {calendar}",
      hint: "Una expresión de calendario solo puede contener letras, dígitos y '*-/,:. '.",
    },
    schedule: {
      text: "No se puede programar {what}",
      hint: "{exc}. Un archivo de unidad se genera a partir de estos valores, así que se limitan a caracteres que no pueden convertirse en una directiva de systemd.",
    },
    schedule_backup_application: {
      text: "No se puede programar una copia para esta aplicación",
      hint: "{exc}. Un archivo de unidad se genera a partir de estos valores, así que se limitan a caracteres que no pueden convertirse en una directiva de systemd.",
    },
    schedule_backups_application: {
      text: "No se pueden programar copias para esta aplicación",
      hint: "{exc}",
    },
    schedule_backups_database: {
      text: "No se pueden programar copias para esta base de datos",
      hint: "{exc}. Un archivo de unidad se genera a partir del nombre de la base de datos, así que se limita a caracteres que no pueden convertirse en una directiva de systemd.",
    },
    schedule_keeps_nothing_server: {
      text: "Una programación que no conserva nada en este servidor necesita un destino",
      hint: "Indica al menos un destino al que enviar las copias (--destination NOMBRE), o conserva las copias aquí.",
    },
    scheduled_backup_failed_verification: {
      text: "La copia programada de {domain} no superó su verificación y no se envió",
      hint: "{problem}. Ejecuta 'noust backup verify {id}' para ver el informe completo.",
    },
  },
  backup_schedules: {
    backup_schedule: {
      text: "No hay programación de copias para {validated}",
    },
    domain_path_request_body: {
      text: "El dominio de la ruta y el del cuerpo de la petición deben coincidir.",
    },
  },
  backup_sealing: {
    backups_sealed_server: {
      text: "Las copias no están selladas en este servidor",
      hint: "Activa antes el sellado: noust backup encryption enable. Después sella lo que ya hay con: noust backup encryption seal-existing",
    },
  },
  backup_timer_options: {
    time_limit: {
      text: "{text} no es un límite de tiempo",
      hint: "Usa un número entero de segundos, o un número con s, m, h o d: 90m, 2h, 1d.",
    },
    time_limit_1_minute: {
      text: "Un límite de tiempo va de 1 minuto a 7 días",
      hint: "Se recibieron {seconds} segundos. Usa 90m, 2h o 3600; déjalo vacío para no poner límite.",
    },
    time_limit_number: {
      text: "Un límite de tiempo es un número",
    },
    time_zone_server_knows: {
      text: "{name} no es una zona horaria que este servidor conozca",
      hint: "Usa un nombre de la base de datos de zonas, como Europe/Madrid, America/Argentina/Buenos_Aires o UTC (timedatectl list-timezones las lista).",
    },
  },
  backup_verify: {
    decompressed: {
      text: "{name} no se pudo descomprimir",
      hint: "gzip -dc informó de que fue bien pero no escribió ningún archivo.",
    },
    valid_gzip_file: {
      text: "{name} no es un archivo gzip válido",
      hint: "{value}",
    },
  },
  backups: {
    backup_destination_exist: {
      text: "El destino de copias {name} no existe",
      hint: "Créalo antes con: noust backup destination add",
    },
    backup_found: {
      text: "No se encuentra la copia: {file_name}",
      hint: "Lista los volcados con: noust db backups",
    },
    backup_found_2: {
      text: "No se encuentra la copia: {validated}",
    },
    backup_run_origin: {
      text: "Una ejecución de copia no puede tener el origen {origin}",
      hint: "Usa uno de estos: {items}.",
    },
    copy_extension_missing: {
      text: "La copia usa extensiones que este PostgreSQL no tiene: {names}",
      hint: "No se ha eliminado nada. Instálalas en el servidor ('noust db extension list {database} -e {engine} --all' lista las que ofrece) o restaura en un motor que las tenga.",
    },
    copy_extension_order: {
      text: "La copia no se ha restaurado: la línea {line} no crea una extensión donde lo hace pg_dump",
      hint: "Noust crea él mismo las extensiones de sus copias, después de sus esquemas y antes de todo lo demás, y esta copia tiene otra cosa delante. Si te fías del fichero, cárgalo como superusuario con 'noust db restore --as-superuser'.",
    },
    copy_prepare_failed: {
      text: "No se ha podido preparar la copia {name} para cargarla",
      hint: "Revisa el espacio libre y los permisos de {place}.",
    },
    copy_privilege_unread: {
      text: "La copia no se ha restaurado: la línea {line} da un permiso de una forma que Noust no lee",
      hint: "Noust da él mismo los permisos de una copia, un GRANT o un REVOKE sobre un objeto por línea, como los escribe pg_dump. Si te fías del fichero, cárgalo como superusuario con 'noust db restore --as-superuser'.",
    },
    copy_statement_refused: {
      text: "PostgreSQL ha rechazado lo que Noust ejecuta él mismo para cargar la copia en {database}",
      hint: "Debajo están sus propias palabras y las sentencias. La base vuelve a quedar como estaba con la copia de seguridad tomada antes de restaurar.",
    },
    copy_superuser_only: {
      text: "La copia contiene objetos que solo puede crear un superusuario: {entries}",
      hint: "No se ha eliminado nada. Una copia la carga el propietario de la base, que no puede crear esos objetos. Si te fías del fichero, cárgalo como superusuario, que te pide confirmación: {command}",
    },
    database_engine_noust_keeps: {
      text: "No es un motor de bases de datos del que Noust guarde volcados: {engine}",
      hint: "Un motor son letras minúsculas y dígitos, como lo lista 'noust db engines'.",
    },
    database_exist: {
      text: "La base de datos '{name}' no existe",
      hint: "Lista las que hay con: noust db list --engine {engine_name}",
    },
    database_needed_delete_copy: {
      text: "Hace falta una base de datos para eliminar una copia de un destino",
      hint: "Indica la base de datos de la que es el volcado: su carpeta allí es la de la base de datos.",
    },
    destination_listed_twice: {
      text: "El destino {name} está listado dos veces",
    },
    dump_format_available: {
      text: "El formato de volcado {dump_format} no está disponible para {display_name}",
      hint: "PostgreSQL admite custom, plain o tar; los demás motores tienen un solo formato.",
    },
    dump_reported_taken_read: {
      text: "El volcado {name} se dio por tomado pero no se puede leer",
      hint: "{exc}. Comprueba los permisos y el espacio de {parent}.",
    },
    dump_restore_into_temporary: {
      text: "El volcado {name} no se restauró en una base de datos temporal",
      hint: "{value}",
    },
    dump_taken_failed_check: {
      text: "El volcado {name} se tomó pero no superó su comprobación",
      hint: "{verify_detail}\n\nEl archivo se conserva en {path}. Toma otro volcado y elimina este con: noust db backup-delete",
    },
    failed_check: {
      text: "{backup_name} no superó su comprobación",
      hint: "{value}",
    },
    failed_check_nothing_restored: {
      text: "{file_name} de {destination} no superó su comprobación; no se restauró nada",
      hint: "{detail}",
    },
    failed_check_sent: {
      text: "{file_name} no superó su comprobación y no se envió a {destination}",
      hint: "{value}",
    },
    key_too_long_name: {
      text: "La clave {engine} es demasiado larga para ser el nombre de una carpeta en un destino",
      hint: "El nombre de una carpeta tiene como máximo {max_folder_name} caracteres; cambia el nombre del proyecto de Compose o del contenedor.",
    },
    mysql_dump_unread: {
      text: "No se ha podido leer {name} para comprobarlo antes de cargarlo",
      hint: "Comprueba que el fichero está entero y se puede leer; debajo va lo que ha dicho el sistema.",
    },
    mysql_quotes_split: {
      text: "No se ha restaurado el volcado: en la línea {line} el cliente mysql y el servidor lo partirían en sentencias distintas",
      hint: "Un objeto del volcado se creó con el sql_mode ANSI_QUOTES y un nombre entre comillas que acaba en una barra invertida, y el cliente mandaría lo que sigue a ese nombre como sentencias aparte, que ejecutaría la cuenta que carga el volcado. Cambia el nombre del objeto o vuelve a crearlo sin ANSI_QUOTES, y haz otro volcado.",
    },
    policy_keeps_nothing_server: {
      text: "Una política que no conserva nada en este servidor necesita un destino",
      hint: "Indica al menos un destino al que enviar los volcados (--to NOMBRE), o conserva los volcados aquí.",
    },
    redis_policy_already_covers: {
      text: "Una política de Redis ya cubre toda la instancia",
      hint: "Una instantánea son todos los slots a la vez: da a la política cualquier base de datos de la instancia, como la 0.",
    },
    redis_restore_new_database: {
      text: "Redis no puede restaurar como una base de datos nueva",
      hint: "Una instantánea sustituye todas las claves de la instancia.",
    },
    redis_snapshot_test_restored: {
      text: "Una instantánea de Redis no se puede restaurar como prueba",
      hint: "Restaurar una sustituye todas las claves de la instancia, así que no se puede probar aparte. Noust la comprueba con redis-check-rdb.",
    },
    redis_snapshot_test_restored_2: {
      text: "Una instantánea de Redis no se puede restaurar como prueba",
      hint: "Sustituiría todas las claves de la instancia.",
    },
    restore_into_temporary_database: {
      text: "{backup_name} no se restauró en una base de datos temporal",
      hint: "{value}",
    },
    superuser_load_ask: {
      text: "Un volcado solo se puede cargar como superusuario en PostgreSQL, no en {display_name}",
      hint: "Quita la opción de superusuario: {display_name} carga el volcado con la cuenta que restaura.",
    },
    whole_number_1: {
      text: "{field_name} debe ser un número entero de 1 a {ceiling}",
      hint: "Déjalo vacío para no poner límite.",
    },
  },
  central_backups: {
    central_holds_copy: {
      text: "La central no guarda la copia {item} de {node}",
    },
    server_named_managed_central: {
      text: "Esta central no gestiona ningún servidor llamado {node}",
    },
    server_named_managed_central_2: {
      text: "Esta central no gestiona ningún servidor llamado {target_node}",
    },
    unknown_kind_copy: {
      text: "Tipo de copia desconocido: {kind}",
      hint: "Los tipos son: {items}.",
    },
  },
  restore_server: {
    bundle_store_read: {
      text: "No se pudo leer el almacén del paquete",
      hint: "{exc}",
    },
    restoring_state_needs_bundle: {
      text: "Restaurar el estado necesita el paquete y su frase de paso",
      hint: "Da las dos cosas, o indica skip_state cuando el estado ya está aquí.",
    },
  },
  self_backup: {
    back_noust_own_state: {
      text: "No se pudo copiar el estado propio de Noust",
      hint: "{exc}. Comprueba el espacio en disco de {directory} y que se pueden leer todos los archivos de los directorios de Noust.",
    },
    backup_destination_exist: {
      text: "El destino de copias {destination} no existe",
      hint: "Créalo antes con: noust backup destination add",
    },
    bundle: {
      text: "No hay ningún paquete en {path}",
      hint: "Lístalos con: noust self-backup list, o da la ruta completa.",
    },
    bundle_failed_verification_sent: {
      text: "El paquete {name} no superó su verificación y no se envió",
      hint: "{items}",
    },
    bundle_hold_store_made: {
      text: "El paquete no contendría ningún almacén, así que no se hace",
      hint: "No hay ningún {store_name} con contenido en {value}, el directorio que guarda el almacén que usa Noust. Ejecuta: noust setup doctor",
    },
    envelope_something_else: {
      text: "{name} es un sobre de otra cosa ({value})",
      hint: "Un paquete del estado propio de Noust tiene la etiqueta {label}.",
    },
    failed_verification: {
      text: "{name} no superó su verificación",
      hint: "{items}",
    },
    hold_safe_archive: {
      text: "{name} no contiene un archivo seguro",
      hint: "{message}",
    },
    holds_noust_own_state: {
      text: "{name} contiene {value}, no el estado propio de Noust",
      hint: "El paquete de una central se comprueba con: noust central backup --verify",
    },
    is_not_in: {
      text: "{path} no está en {directory}",
      hint: "Aquí solo se puede eliminar un paquete que este servidor guarda.",
    },
    name_bundle: {
      text: "{name_or_path} no es el nombre de un paquete",
      hint: "Lístalos con: noust self-backup list",
    },
    name_bundle_2: {
      text: "{name} no es el nombre de un paquete",
    },
    noust_bundle: {
      text: "{name} no es un paquete de Noust",
      hint: "{details}",
    },
    passphrase_given_none_stored: {
      text: "No se dio ninguna frase de paso y no hay ninguna guardada",
      hint: "Da una con la petición, o configura la programación con una frase de paso.",
    },
    passphrase_least_characters: {
      text: "La frase de paso debe tener al menos {min_passphrase_length} caracteres",
      hint: "Todo lo que protege el paquete es tan fuerte como su frase de paso.",
    },
    passphrase_stored_scheduled_backup: {
      text: "No hay ninguna frase de paso guardada para la copia programada del estado propio de Noust",
      hint: "Vuelve a ponerla con: noust self-backup schedule set",
    },
    readable_manifest: {
      text: "{name} no tiene un manifiesto legible",
      hint: "{exc}",
    },
    schedule_keeps_nothing_server: {
      text: "Una programación que no conserva nada en este servidor necesita un destino",
      hint: "Indica al menos un destino al que enviar los paquetes (--to NOMBRE), o conserva los paquetes aquí.",
    },
    schedule_needs_passphrase_seal: {
      text: "Una programación necesita una frase de paso con la que sellar sus paquetes",
      hint: "Da una con la opción de frase de paso; Noust la guarda en su almacén de secretos para que el temporizador funcione sin supervisión. Guarda una copia por tu cuenta: sin ella no se abre ningún paquete.",
    },
    whole_number_1: {
      text: "{name} debe ser un número entero de 1 a {ceiling}",
      hint: "Déjalo vacío para no poner límite.",
    },
  },
  self_restore: {
    bundle_holds_secrets_sealed: {
      text: "El paquete contiene secretos sellados con una clave que no lleva",
      hint: "No se cambió nada. Restaura la clave del paquete (el archivo {named} de un paquete que la tenga), o restaura sin los secretos y vuelve a introducir las credenciales.",
    },
    bundle_names_path: {
      text: "El paquete nombra una ruta que no debe: {relative}",
      hint: "Una ruta de un paquete es relativa y se queda dentro del directorio en el que se restaura. No se restauró nada.",
    },
    bundle_store_schema_v: {
      text: "El almacén del paquete es del esquema v{version}; este Noust entiende hasta la v{schema_version}",
      hint: "Instala la versión de Noust que lo tomó, o una más nueva, y restaura. No se cambió nada.",
    },
    bundle_verify_nothing_restored: {
      text: "El paquete no se verifica; no se restauró nada",
      hint: "{items}",
    },
    restore_stopped: {
      text: "La restauración se detuvo: {message}",
      hint: "{details}{kept}\nSe volvieron a iniciar los servicios que estaban en marcha.",
    },
    restore_stopped_file_written: {
      text: "La restauración se detuvo en un archivo que no se pudo escribir",
      hint: "{exc}.{kept}",
    },
    restored_store_opened_version: {
      text: "Esta versión de Noust no pudo abrir el almacén restaurado",
      hint: "{exc}",
    },
    secret_bundle_opened_key: {
      text: "El secreto {name} del paquete no se puede abrir con la clave que lleva el paquete",
      hint: "{message}. No se cambió nada. Restáuralo en el tipo de servidor del que vino, o vuelve a introducir esa credencial cuando termine la restauración.",
    },
    secret_sealed_again_under: {
      text: "No se pudo volver a sellar un secreto con la clave de este servidor: {message}",
      hint: "{value}",
    },
    server_already_holds_noust: {
      text: "Este servidor ya tiene estado de Noust, y una restauración lo sustituye",
      hint: "Restaura sobre una instalación limpia, o confirma con --force. Antes se toma un paquete de lo que hay aquí, para poder devolverlo.",
    },
    symbolic_link_nothing_restored: {
      text: "{walker} es un enlace simbólico; no se restaura nada a través de uno",
      hint: "Quita el enlace, o restaura sobre una instalación limpia.",
    },
    take_bundle_before_replacing: {
      text: "No se pudo tomar un paquete de lo que hay aquí antes de sustituirlo",
      hint: "{details}\nArregla eso, o restaura sin copia de seguridad previa: noust self-backup restore --no-safety-copy",
    },
  },
  volume_backup_records: {
    consistency_mode: {
      text: "{consistency} no es un modo de consistencia",
      hint: "Usa uno de estos: {items}.",
    },
  },
  volume_backups: {
    application_data_target: {
      text: "Esta aplicación no tiene el destino de datos {unknown}",
      hint: "Sus destinos son: {value}. Añade un directorio con --path.",
    },
    application_started_again_after: {
      text: "La aplicación no se pudo volver a iniciar tras la restauración",
      hint: "{items}",
    },
    archive: {
      text: "No se pudo archivar {source}",
      hint: "{exc}. Comprueba que los datos se pueden leer y que el disco tiene espacio.",
    },
    archive_match_digest_nothing: {
      text: "El archivo de {id} no coincide con su resumen; no se restauró nada",
    },
    backup_failed_verification_sent: {
      text: "La copia {id} no superó su verificación y no se envió",
      hint: "{items}",
    },
    could_not: {
      text: "No se pudo {what}",
      hint: "{value}",
    },
    create_restore_workspace_beside: {
      text: "No se pudo crear un espacio de restauración junto a {destination}",
      hint: "{exc}",
    },
    data: {
      text: "{file_name} son los datos de {domain}, no de {domain2}",
      hint: "Restáuralo en la aplicación a la que pertenece.",
    },
    data_back_up: {
      text: "{domain} no tiene datos que copiar ahora",
      hint: "Sus directorios de datos declarados todavía no existen. {value}",
    },
    declares_data_back_up: {
      text: "{domain} no declara datos que copiar",
      hint: "Declara una ruta persistente al desplegar (--persist RUTA), o añade un directorio a esta política con --path.",
    },
    docker_reported_success_produced: {
      text: "Docker informó de que fue bien pero no produjo ningún archivo para el volumen {volume}",
      hint: "Busca {value}.",
    },
    failed_archive_volume: {
      text: "No se pudo archivar el volumen {volume}",
      hint: "{value}",
    },
    failed_check: {
      text: "{backup_id} no superó su comprobación",
      hint: "{items}",
    },
    failed_check_nothing_restored: {
      text: "{id} no superó su comprobación; no se restauró nada",
      hint: "{items}",
    },
    failed_check_sent: {
      text: "{backup_id} no superó su comprobación y no se envió a {destination}",
      hint: "{items}",
    },
    failed_restore: {
      text: "No se pudo restaurar {destination}",
      hint: "{exc}",
    },
    failed_restore_volume: {
      text: "No se pudo restaurar el volumen {source}",
      hint: "{value}",
    },
    failed_write_metadata: {
      text: "No se pudieron escribir los metadatos de {backup_id}",
      hint: "{exc}",
    },
    hold_file: {
      text: "{name} no contiene el archivo {name2}",
    },
    list_containers: {
      text: "No se pudieron listar los contenedores de {domain}",
      hint: "{value}",
    },
    longer_declares: {
      text: "{domain} ya no declara {target}",
      hint: "Vuelve a añadirlo (una ruta persistente, o --path en la política) y restaura de nuevo; no se restauró nada.",
    },
    metadata: {
      text: "{file_name} no tiene metadatos en {destination}",
      hint: "No lo envió Noust, así que no se sabe qué contiene ni adónde va. No se restauró nada.",
    },
    path_inside_application_data: {
      text: "{raw} no es una ruta dentro de los datos de la aplicación",
      hint: "Da una ruta relativa a donde viven los datos, como 'uploads' o 'storage/app', sin '..'.",
    },
    path_server: {
      text: "{key} no tiene ruta en este servidor",
    },
    policy_keeps_nothing_server: {
      text: "Una política que no conserva nada en este servidor necesita un destino",
      hint: "Indica al menos un destino al que enviar las copias (--to NOMBRE), o conserva las copias aquí.",
    },
    restoring_failed: {
      text: "Falló la restauración de {id}: {message}",
      hint: "{value}",
    },
    restoring_failed_putting_data: {
      text: "Falló la restauración de {destination} y también falló devolver sus datos",
      hint: "{failure}\n{exc}\nLos datos que tenía están en {previous}.",
    },
    started_again_after_data: {
      text: "{domain} no se pudo volver a iniciar tras copiar sus datos",
      hint: "{items}\nInícialo con: noust start {domain}. La copia en sí no se ve afectada.",
    },
    volume_backup_found: {
      text: "No se encuentra la copia de volumen: {backup_id}",
      hint: "Lístalas con: noust backup volumes list",
    },
    volume_backup_found_2: {
      text: "No se encuentra la copia de volumen: {backup_id}",
    },
  },
  http3: {
    nginx_refused_site_holds: {
      text: "nginx rechazó el sitio que tiene el socket QUIC",
      hint: "{errors}",
    },
    apache: {
      text: "Las compilaciones estándar de Apache no tienen HTTP/3",
      hint: "Sirve este sitio con nginx 1.25 o posterior para usar HTTP/3.",
    },
    no_version: {
      text: "No se pudo leer la versión de nginx",
      hint: "Ejecuta: {command}",
    },
    not_built: {
      text: "Este nginx {version} se compiló sin --with-http_v3_module",
      hint: "Instala la compilación de nginx.org, que lo incluye.",
    },
    too_old: {
      text: "nginx {version} es anterior a la 1.25.0, la primera con HTTP/3",
      hint: "Instala un nginx más nuevo: los paquetes de nginx.org (https://nginx.org/en/linux_packages.html) lo traen en Debian, Ubuntu y los sistemas RPM.",
    },
  },
  log_retention: {
    days_number: {
      text: "days es un número de {min_days} a {max_days}",
    },
    most_disk_number_megabytes: {
      text: "El máximo de disco es un número de megabytes de {min_mb} a {max_mb}",
    },
    name_keep_days_max: {
      text: "Indica qué conservar: --days, --max-use o --persistent",
    },
    read: {
      text: "No se pudo leer {dropin}",
      hint: "{exc}",
    },
    retention_written_journald_restarted: {
      text: "Se escribió la retención pero no se pudo reiniciar journald",
      hint: "{value}",
    },
    written_noust: {
      text: "{dropin} no lo escribió Noust",
      hint: "Aparta ese archivo, o define tú la retención en él.",
    },
    written_noust_2: {
      text: "{dropin} no lo escribió Noust",
      hint: "Se deja como está.",
    },
    dropin_foreign: {
      text: "{dropin} existe y no lo escribió Noust, así que se deja como está.",
    },
    journal_volatile: {
      text: "El journal se guarda en memoria y se pierde en cada reinicio. Añade --persistent para conservarlo.",
    },
  },
  log_search: {
    level: {
      text: "{level} no es un nivel",
      hint: "Los niveles son: {items}.",
    },
    limit_number_1: {
      text: "limit es un número de 1 a {max_limit}",
    },
    time: {
      text: "{text} no es una hora",
      hint: "Usa segundos de época, un tiempo atrás como 15m, 2h o 7d, o una fecha como 2026-10-16.",
    },
    window_ends_before_starts: {
      text: "La ventana termina antes de empezar",
    },
    window_longer_journal_hold: {
      text: "La ventana es más larga de lo que el journal puede guardar",
      hint: "Pide como máximo {value} días cada vez.",
    },
    container_unreadable: {
      text: "{domain}: no se pudo leer {service} ({reason})",
    },
    containers_unlisted: {
      text: "{domain}: no se pudieron listar sus contenedores ({reason})",
    },
    journal_failed: {
      text: "No se pudo buscar en el journal: {reason}",
    },
    no_app_matches: {
      text: "Ninguna aplicación en la que puedas buscar coincide con {names}",
    },
    stacks_no_levels: {
      text: "Los contenedores de los stacks de Docker no tienen niveles, así que no se busca en ellos cuando la consulta nombra un nivel.",
    },
  },
  waf: {
    nginx_refused_waf_rules: {
      text: "nginx rechazó las reglas del WAF",
      hint: "{errors}",
    },
    noust_installs_waf_debian: {
      text: "Noust instala el WAF solo en Debian y Ubuntu",
      hint: "En otros sistemas instala el módulo ModSecurity de nginx y el OWASP Core Rule Set desde tu distribución o desde nginx.org, y activa después el WAF.",
    },
    packages_installed: {
      text: "No se pudieron instalar los paquetes",
      hint: "Debajo está la salida del gestor de paquetes.",
    },
    waf_packages_complete: {
      text: "Los paquetes del WAF no están completos",
      hint: "Reinstala libnginx-mod-http-modsecurity y modsecurity-crs.",
    },
    base_missing: {
      text: "Faltan los ajustes base de ModSecurity o el archivo de configuración del Core Rule Set",
      hint: "Reinstala los paquetes: libnginx-mod-http-modsecurity y modsecurity-crs.",
    },
    module_missing: {
      text: "nginx no tiene el módulo ModSecurity",
      hint: "Instálalo: {command} (Debian y Ubuntu: libnginx-mod-http-modsecurity y modsecurity-crs).",
    },
    module_not_loaded: {
      text: "El módulo ModSecurity está instalado pero nginx no lo carga",
      hint: "Cárgalo con una línea load_module en nginx.conf (Debian y Ubuntu: {command}).",
    },
    not_nginx: {
      text: "Aquí el WAF es el de nginx: Noust maneja ModSecurity a través de nginx",
      hint: "Sirve este sitio con nginx para usar el WAF.",
    },
    rules_missing: {
      text: "El OWASP Core Rule Set no está instalado",
      hint: "Instálalo: {command} (Debian y Ubuntu: modsecurity-crs).",
    },
  },
  delivery: {
    time_limit: {
      text: "Se detuvo la operación «{operation}» de {domain}: tardó más que el tiempo máximo de despliegue de este servidor ({limit}). No se tocó nada de lo que estaba sirviendo. Sube el límite con 'noust config set deploy.max_minutes <minutos>' (0 es sin límite).",
    },
    time_limit_deploy: {
      text: "Se detuvo el despliegue de {domain}: tardó más que el tiempo máximo de despliegue de este servidor ({limit}). No se tocó nada de lo que estaba sirviendo. Sube el límite con 'noust config set deploy.max_minutes <minutos>' (0 es sin límite).",
    },
    time_limit_update: {
      text: "Se detuvo la actualización de {domain}: tardó más que el tiempo máximo de despliegue de este servidor ({limit}). No se tocó nada de lo que estaba sirviendo. Sube el límite con 'noust config set deploy.max_minutes <minutos>' (0 es sin límite).",
    },
  },
  redirect: {
    host: {
      text: "El host pedido no es un nombre ni una dirección",
      hint: "Escribe el nombre o la dirección, como mucho con un puerto detrás.",
    },
    port: {
      text: "{name} no es un puerto",
      hint: "Escribe un número del 1 al 65535, o quita {name}.",
    },
    port_console: {
      text: "{setting} es el puerto de la propia consola ({port})",
      hint: "La consola habla TLS en él: la redirección necesita un puerto propio.",
    },
    port_open: {
      text: "No se puede abrir el puerto {port} para la redirección a la consola",
      hint: "{reason}. Lo tiene otro programa: elige otro con {setting}, o quítalo. A la consola no le afecta.",
    },
    target: {
      text: "La petición no es para una ruta de la consola",
      hint: "Solo se redirige una ruta con su consulta, tal como las escribe un navegador.",
    },
  },
  config: {
    deploy_here_not_from_console: {
      text: "El despliegue en el Docker de esta máquina no se activa desde la consola",
      hint: "Da a esta central el poder de root sobre la máquina, así que se pide donde se escribe el fichero compose que monta el socket de Docker: añade NOUST_DEPLOY_HERE=containers a su entorno (mira la guía de desplegar donde corre la central) y vuelve a crear el contenedor.",
    },
  },
  collect: {
    ceiling: {
      text: "{node} no deja que esta central recoja sus copias",
      hint: "Su nivel de acceso para una central está por debajo de admin, y una copia se lleva el .env y las bases de datos de todas las aplicaciones, que es más de lo que promete el nivel deploy. En {node}, como root, ejecuta 'noust fleet access --level admin' para permitirlo, o deja las copias donde están.",
    },
  },
  compose_guard: {
    mount_link: {
      text: "{who}: monta {source} de este servidor, a través del enlace {link} que lleva a {target}, fuera de la aplicación",
    },
    inside_written: {
      text: "{who}: se le da {source}, que está dentro de {folder}, y {writer} puede escribir en {folder}: lo que Docker encuentre ahí al arrancar el contenedor es lo que quede bajo ese nombre, un enlace a cualquier lugar de este servidor incluido. Monta {folder} en solo lectura (:ro), o deja {source} fuera de ella",
    },
    inside_written_now: {
      text: "{who}: se le da {source}, que está dentro de {folder}, y {writer}, que está en marcha ahora, todavía puede escribir en {folder}: lo que Docker encuentre ahí es lo que haya quedado bajo ese nombre, un enlace a cualquier lugar de este servidor incluido. Para la pila primero, para que no queden sus contenedores, y vuelve a desplegarla",
    },
    mount_moved: {
      text: "{who}: corre con {source}, que ahora es un enlace a {target} en una carpeta que un contenedor de la pila puede escribir: lo que tiene montado es a donde llevaba ese enlace cuando arrancó, no la carpeta que la pila nombra",
    },
    path_unresolved: {
      text: "{who}: nombra {source}, que no se puede seguir hasta un lugar de este servidor (un bucle de enlaces, un directorio que no se puede leer o un nombre que no es una ruta): no se puede juzgar qué daría",
    },
    runtime_socket: {
      text: "{who}: monta el socket de un motor de contenedores ({source}): puede arrancar un contenedor con el sistema de archivos raíz de este servidor",
    },
    door_noust: {
      text: "{who}: nombra {source} en {key}: es la configuración y los secretos propios de Noust, que ninguna pila puede leer",
    },
    door_contains_noust: {
      text: "{who}: nombra {source} en {key}: contiene {directory}, donde Noust guarda su configuración y sus secretos, que ninguna pila puede leer",
    },
    door_all_apps: {
      text: "{who}: nombra {source} en {key}: contiene los archivos de todas las aplicaciones, también los de las demás, que ninguna pila puede leer",
    },
    door_other_app: {
      text: "{who}: nombra {source} en {key}: son los archivos de otra aplicación, que ninguna pila puede leer",
    },
    door_outside: {
      text: "{who}: nombra {source} en {key}, fuera de la aplicación: Docker leería un archivo de este servidor que no es del repositorio",
    },
    door_link: {
      text: "{who}: nombra {source} en {key}, a través del enlace {link} que lleva a {target}, fuera de la aplicación",
    },
    remote_context: {
      text: "{who}: construye desde {source}, que Docker descargaría de la red: nada en este servidor comprueba adónde va esa petición",
    },
    remote_include: {
      text: "el archivo compose incluye {source}, que Compose descargaría de la red: nada en este servidor comprueba adónde va esa petición",
    },
    devices: {
      text: "{who}: recibe el dispositivo {device} del servidor",
    },
    capabilities_machine: {
      text: "{who}: añade la capacidad {capability}, que le da este servidor",
    },
    cgroup_parent: {
      text: "{who}: se ejecuta en el cgroup {parent} de este servidor, fuera de los límites que Docker le da",
    },
    runtime: {
      text: "{who}: se ejecuta con el runtime {runtime} y no con el de Docker: lo que ese runtime hace con el contenedor no es lo que hace el de Docker",
    },
    build_privileged: {
      text: "{who}: construye con privilegios elevados (build.privileged): la construcción puede llegar a este servidor",
    },
    build_host_network: {
      text: "{who}: construye en la red propia de este servidor (build.network: host)",
    },
    provider: {
      text: "{who}: ejecuta el programa {provider} de este servidor al arrancar la pila, fuera de cualquier contenedor",
    },
    api_socket: {
      text: "{who}: recibe el socket de la API de Docker (use_api_socket): puede arrancar un contenedor con el sistema de archivos raíz de este servidor",
    },
    hook_privileged: {
      text: "{who}: ejecuta un comando de {hook} con privilegios ampliados (privileged): más de lo que tiene su contenedor, en este servidor",
    },
    build_entitlement: {
      text: "{who}: construye con el permiso {entitlement}, que deja a la construcción llegar a este servidor",
    },
    confinement_replaced: {
      text: "{who}: sustituye su confinamiento por un perfil propio ({option}): un perfil puede permitir todo lo que el predeterminado prohíbe",
    },
    gpus: {
      text: "{who}: recibe las tarjetas gráficas u otros dispositivos de este servidor a través de su controlador (gpus, o dispositivos reservados en deploy)",
    },
    models: {
      text: "{who}: usa modelos que sirve el ejecutor de modelos de este servidor ({models})",
    },
    model_flags: {
      text: "{who}: pasa al ejecutor de modelos de este servidor opciones propias (runtime_flags): son opciones de un programa que se ejecuta en este servidor",
    },
    network_driver: {
      text: "{who}: usa el controlador de red {driver}, que no está aislado de las tarjetas de red de este servidor (host, macvlan e ipvlan llegan a ellas) o es un complemento que Noust no conoce",
    },
    network_bridge: {
      text: "{who}: conecta la pila al puente {bridge} de este servidor, que la pila no crea",
    },
    volume_driver: {
      text: "{who}: usa el controlador de volúmenes {driver}, un complemento que Noust no conoce: no se puede juzgar qué nombran sus opciones en este servidor",
    },
    unknown_key: {
      text: "{who}: usa {key}, y Noust no sabe qué le da esa clave al contenedor: puede que el archivo compose esté escrito para un Compose más nuevo que esta comprobación",
    },
    composition_not_a_file: {
      text: "el archivo compose trae {path} ({key}), que no existe o no es un archivo: no se puede juzgar lo que trae",
    },
    composition_unreadable: {
      text: "el archivo compose trae {path} ({key}), que Noust no pudo leer como documento compose (no es texto, no es YAML válido o no es un mapa de claves): no se puede juzgar lo que trae",
    },
    composition_too_large: {
      text: "el archivo compose trae {path} ({key}), que pesa más de 1 MiB: no se puede juzgar lo que trae",
    },
    composition_too_deep: {
      text: "el archivo compose trae {path} ({key}) desde archivos anidados demasiado hondo o entre demasiados archivos: no se puede juzgar lo que trae",
    },
    door_unseen: {
      text: "{who}: nombra su {key} mediante una variable, y este Docker Compose no dice adónde lleva (no guarda ninguna ruta de él): no se puede juzgar adónde lleva",
    },
    project_names: {
      text: "el archivo compose da a la pila su propio proyecto {name} (name: o COMPOSE_PROJECT_NAME) y el de esta aplicación es {project}: todo lo que crea la pila lleva el nombre de su proyecto",
    },
    project_taken: {
      text: "el archivo compose ejecuta la pila como el proyecto {name}, que es de {owner}: Compose se haría con lo que ese proyecto tiene",
    },
    volume_taken: {
      text: "{who}: usa el volumen {name}, que es de {owner}, no de esta aplicación",
    },
    network_taken: {
      text: "{who}: usa la red {name}, que es de {owner}, no de esta aplicación",
    },
    container_taken: {
      text: "{who}: da a su contenedor el nombre {name}, que es de {owner}, no de esta aplicación",
    },
    image_taken: {
      text: "{who}: ejecuta la imagen {name}, que construyó {owner}: su código no es de esta aplicación",
    },
    external_volume: {
      text: "{who}: usa el volumen {name}, que esta pila no crea: le da lo que otra persona guarde ahí",
    },
    not_available: {
      text: "{who}: usa {name}, que no está disponible para esta aplicación",
    },
    found_volume: {
      text: "{who}: tiene el nombre fijo {name}, y en este servidor ya hay un volumen con ese nombre que esta pila no ha creado: Compose lo usaría con lo que tenga dentro",
    },
    found_network: {
      text: "{who}: tiene el nombre fijo {name}, y en este servidor ya hay una red con ese nombre que esta pila no ha creado: la une a todo lo demás que haya en ella",
    },
    volumes_left: {
      text: "Este servidor todavía guarda los volúmenes de una aplicación anterior de {domain}",
      hint: "Una aplicación nueva ahí los abriría, y no son suyos. Usa otro dominio o pide a quien administra el servidor que borre los que ya no hagan falta: {command}",
    },
    external_network: {
      text: "{who}: usa la red {name}, que esta pila no crea: la une a todo lo demás que haya en esa red",
    },
    preview_no_port: {
      text: "Una vista previa necesita un puerto en el que publicar la pila",
      hint: "A las vistas previas se les da uno al crearlas, y esta no tiene ninguno guardado. Elimínala y vuelve a crearla.",
    },
    preview_copy_taken: {
      text: "{name} está en el repositorio, así que una vista previa no puede escribir su propio archivo compose",
      hint: "Noust escribe el archivo compose que ejecuta una vista previa junto al original, con este nombre. Cambia el nombre del archivo del repositorio o elimínalo.",
    },
    preview_composed: {
      text: "No se puede hacer una vista previa de un archivo compose que incluye o extiende otro archivo: lo que aporta el otro archivo (sus servicios, sus puertos, nombres y montajes) no está en el documento que Noust hace propio de la vista previa",
      hint: "Escribe los servicios en el propio archivo compose, o despliega esta pila sin vistas previas.",
    },
    preview_unresolved: {
      text: "{domain} no se ha arrancado: una vista previa monta lo que resulta de resolver su archivo compose con las variables de la vista previa, y Docker Compose no ha podido resolverlo ({problem})",
      hint: "Da un valor para la vista previa a cada variable que use el archivo compose (sus variables se copian de las del original) y vuelve a construirla: {command}",
    },
    paths_unresolved: {
      text: "el archivo compose nombra rutas de este servidor mediante variables y Docker Compose no pudo resolver la pila ({problem}): no se puede juzgar adónde llevan",
    },
    adopt_host_access: {
      text: "Adoptar {domain} pone bajo Noust una pila cuyos contenedores tienen lo que hay en este servidor",
      hint: "{lines}\n\nCada línea de arriba da a un contenedor algo de este servidor, y adoptar la pila equivale a ser root: queda registrado como aceptado, con quién y cuándo, como la excepción de compose de {domain}. Si aun así quieres adoptarla: {command}",
    },
    adopted_host_access: {
      text: "Registrado como aceptado por {who}: los contenedores de {domain} conservan lo que tienen de este servidor ({count}). Para retirarlo: {command}",
    },
    asks_for_root: {
      text: "El archivo compose de {domain} pide ser root en este servidor",
      hint: "{lines}\n\nEl archivo compose viene del repositorio y Docker lo ejecuta como root: lo de arriba da este servidor a un contenedor, y la pila no funcionaba con ello antes. Quítalo, o registra por qué lo necesita esta pila y vuelve a desplegar: {command}",
    },
    cannot_tell_what_it_has: {
      text: "Docker no ha dicho qué tienen ya de este servidor los contenedores de {domain}",
      hint: "{lines}\n\nEl archivo compose pide lo que a una pila nueva se le rechaza, y si esta pila ya funcionaba con ello se lee de sus contenedores, que no se han podido consultar. Comprueba que Docker funciona (systemctl status docker) y vuelve a desplegar; o registra por qué la necesita esta pila: {command}",
    },
    asks_for_what_no_stack_may: {
      text: "El archivo compose de {domain} llega a lo que ninguna pila puede alcanzar",
      hint: "{lines}\n\nLo que es de otra aplicación o de Noust (sus archivos, sus volúmenes, sus imágenes, su proyecto) no es para que lo use una pila, y ninguna excepción lo permite. Quítalo del archivo compose.",
    },
    host_access_changed: {
      text: "Lo que {domain} da a este servidor ya no es lo que se te enseñó, así que no se ha aceptado nada",
      hint: "Estas son las líneas ahora:\n{lines}\n\nCada línea da a un contenedor algo de este servidor, y adoptar la pila equivale a ser root. Léelas otra vez: se acepta lo que tienes delante. Si aun así quieres adoptarla: {command}",
    },
  },
  compose_gate: {
    refused: {
      text: "{domain} no se ha iniciado: lo que resuelve ahora su archivo compose da a un contenedor lo que la pila no tenía aceptado",
      hint: "{lines}\n\nAlgo que la pila lee ha cambiado desde que se desplegó: su .env, un archivo de su árbol, un archivo incluido o una variable. No se ha iniciado ni parado nada. Vuelve a desplegarla, que juzga el cambio: {update_command}. O registra por qué lo necesita: {command}",
    },
    cannot_tell: {
      text: "{domain} no se ha iniciado: no se ha podido juzgar lo que resuelve su archivo compose",
      hint: "{problem}\n\nUn arranque que no se puede juzgar no se hace. Corrige lo que se dice arriba y vuelve a arrancarla, o despliégala de nuevo: {update_command}",
    },
    env_refused: {
      text: "No se ha cambiado el entorno de {domain}: con él la pila recibiría lo que no tenía aceptado",
      hint: "{lines}\n\nUna variable puede apuntar un montaje, un archivo o una opción de la pila a otro sitio, y la pila arranca con el entorno tal como está escrito. Quita el cambio, o registra por qué lo necesita la pila: {command}",
    },
    will_recreate: {
      text: "{domain}: su próxima actualización, recarga o reinicio vuelve a crear {services}, aunque no ha cambiado nada en ellos",
      hint: "La pila ahora arranca desde el modelo que Noust ha juzgado en vez de volver a leer sus archivos, y el Docker Compose de esta máquina los distingue una vez. Los contenedores se crean de nuevo con las mismas imágenes y conservan sus volúmenes. Para elegir el momento, ejecuta en un rato tranquilo: {command}",
    },
    own: {
      text: "{domain}: esta pila arranca sin la comprobación de su arranque: su unidad es tuya (no lleva la línea '# Generated by Noust') y Noust no escribe nada en una unidad que no es suya. Lo que arranca Noust por sí mismo se sigue juzgando igual",
      hint: "Para tener la comprobación también cuando la arranca systemd, devuelve la línea y ejecuta: {command}",
    },
    edited: {
      text: "{domain}: esta pila no arranca como la escribió Noust: su unidad lleva la línea '# Generated by Noust' pero su arranque no es el que escribe Noust ({start}), así que Noust no le pone ninguna comprobación delante. Lo que arranca Noust por sí mismo se sigue juzgando igual",
      hint: "Vuelve a desplegar la pila, que escribe su unidad como lo hace Noust, o haz tuya la unidad borrando su primera línea, y Noust la deja en paz. Después vuelve a preguntar con: {retry_command}",
    },
    start_replaced: {
      text: "{domain}: lo que arranca esta pila no es lo que Noust escribió y juzgó: un añadido de su unidad ({paths}) sustituye {directives}, y Noust nunca cambia un añadido tuyo. Lo que arranca Noust por sí mismo se sigue juzgando igual",
      hint: "Quita de ese archivo la línea que vacía, reasigna o añade a {directives} y ejecuta: {command}. Noust lo vuelve a mirar solo, y al momento con: {retry_command}",
    },
    pending: {
      text: "{domain}: Noust todavía no ha puesto esta pila bajo la comprobación de su arranque (días esperando: {days})",
      hint: "{reason}. Arranca como siempre, y Noust vuelve a intentarlo solo; o ejecuta: {command}",
    },
    overridden: {
      text: "{domain}: esta pila arranca sin la comprobación de su arranque: un añadido de su unidad ({paths}) sustituye lo que ejecuta la unidad ({directives}), y Noust nunca cambia un añadido tuyo. Lo que arranca Noust por sí mismo se sigue juzgando igual",
      hint: "Quita de ese archivo la línea que vacía o reasigna {directives} y ejecuta: {command}. Noust lo vuelve a mirar solo, y al momento con: {retry_command}",
    },
    unverified: {
      text: "{domain}: Noust no ha podido saber si la comprobación de su arranque se ejecuta antes de arrancar esta pila: {reason}",
      hint: "Hasta que pueda, Noust no dice nada de la comprobación de esta pila. Mira lo que ejecuta systemd con: {command} y vuelve a preguntar con: {retry_command}",
    },
  },
  compose_adopt: {
    no_repository: {
      text: "{path} no tiene repositorio, así que Noust no descarga código para ella. Registrarla en Noust no cambia nada de lo que está en marcha. La primera actualización descarga las imágenes que nombra el archivo compose y recrea solo los contenedores cuya imagen o ajustes hayan cambiado. Si prefieres seguir un repositorio, clónalo en esa carpeta y vuelve a registrar la pila indicándolo como origen.",
    },
    nothing_ran: {
      text: "Todavía no se ha puesto en marcha nada creado con {file}, así que no hay nada corriendo que conservar tal cual. Registrar la pila la guarda con el nombre de proyecto {project} y no arranca nada; el primer arranque crea todo lo que describe el archivo.",
    },
    nothing_ran_named: {
      text: "Todavía no se ha puesto en marcha nada creado con {file}, así que no hay nada corriendo que conservar tal cual. Registrar la pila la guarda con el nombre de proyecto que le da su propio archivo y no arranca nada; el primer arranque crea todo lo que describe el archivo.",
    },
    dirty_checkout: {
      text: "El checkout tiene cambios en archivos que git sigue; la próxima actualización los restablece a como están en la rama (los archivos que git no sigue, como .env y los datos, se conservan).",
    },
    no_site: {
      text: "Ningún sitio de sites-available responde en {domain}; el servidor web no sirve nada en ese nombre hasta que haya uno.",
    },
    site_not_enabled: {
      text: "El sitio {site} no está activado.",
    },
    loopback_only: {
      text: "Publica su puerto solo en 127.0.0.1: se llega a él desde el propio NAS, pero no desde tu red. Publícalo en la red en tu archivo compose, o accede a él a través de un proxy inverso en el NAS.",
    },
    restart_stopped: {
      text: "{container} está detenido con la política '{policy}': cuando el NAS se reinicie nada lo vuelve a arrancar, y sin una unidad de Noust no lo hace nada más.",
    },
    restart_policy: {
      text: "{container} tiene la política de reinicio '{policy}': cuando el NAS se reinicie nada lo vuelve a arrancar, y sin una unidad de Noust no lo hace nada más. Noust no cambia tu archivo compose; añade restart: unless-stopped al servicio.",
    },
  },
  security_checks: {
    public_listener_anyone: {
      text: "Estos servicios escuchan en todas las interfaces y el cortafuegos deja que cualquiera llegue a ellos.",
    },
    public_listener_some: {
      text: "Estos servicios escuchan en todas las interfaces y el cortafuegos deja que lleguen a ellos algunas direcciones.",
    },
  },
  hash_bucket: {
    nginx_refused: {
      text: "nginx rechazó {directive}, así que el archivo que lo define se ha vuelto a quitar",
      hint: "{errors}",
    },
    not_read: {
      text: "nginx no lee {path}, así que {directive} no está definido",
      hint: "La configuración principal de nginx no incluye el directorio sites-enabled, donde Noust escribe sus sitios. Define {directive} con el valor {size} dentro de su bloque http, a mano.",
    },
  },
  console_exposure: {
    second_factor_account: {
      text: "La consola no se publica mientras {name} pueda iniciar sesión sin segundo factor",
      hint: "Dale a {name} un autenticador o una llave de acceso (Seguridad, tras iniciar sesión), o impide que esa cuenta inicie sesión con {disable_command}. El segundo factor del token de acceso no cuenta mientras una cuenta pueda iniciar sesión.",
    },
    second_factor_last_owner: {
      text: "La consola no se publica mientras {name} pueda iniciar sesión sin segundo factor",
      hint: "{name} es la última cuenta que puede usar el rol de propietario, así que no se puede desactivar: dale un autenticador o una llave de acceso (Seguridad, tras iniciar sesión). El segundo factor del token de acceso no cuenta mientras una cuenta pueda iniciar sesión.",
    },
    second_factor_accounts: {
      text: "La consola no se publica mientras {count} cuentas puedan iniciar sesión sin segundo factor: {names}",
      hint: "Dale a cada una un autenticador o una llave de acceso (Seguridad, tras iniciar sesión), o impide que alguna inicie sesión, por ejemplo con {disable_command}. El segundo factor del token de acceso no cuenta mientras una cuenta pueda iniciar sesión.",
    },
    second_factor_token: {
      text: "La consola no se publica: su token de acceso no tiene segundo factor",
      hint: "Actívalo con {enroll_command}, que muestra un secreto para un autenticador, y con {confirm_command} compruébalo con los seis dígitos que muestre el autenticador. O crea la primera cuenta con {create_command} y dale un autenticador o una llave de acceso.",
    },
    second_factor_token_pending: {
      text: "La consola no se publica: el segundo factor del token de acceso se empezó y nunca se confirmó",
      hint: "Termínalo con {confirm_command}, con los seis dígitos que muestre ahora tu autenticador. Si perdiste el secreto, {enroll_command} da uno nuevo.",
    },
    second_factor_unreadable: {
      text: "La consola no se publica: no se han podido leer las cuentas ({reason})",
      hint: "No se publica a ciegas. Comprueba que el almacén se puede leer con {stats_command} y vuelve a intentarlo.",
    },
  },
  attention: {
    container_restarting: {
      text: "Su contenedor {container} se está reiniciando ahora mismo",
    },
    container_loop: {
      text: "Su contenedor {container} se reinicia sin parar: {restarts} veces en los últimos {minutes} minutos",
    },
    container_loop_oom: {
      text: "Se queda sin memoria: su contenedor {container} se ha reiniciado {restarts} veces en los últimos {minutes} minutos",
    },
    container_loop_oom_limit: {
      text: "Se queda sin memoria (límite de {limit_mb} MB): su contenedor {container} se ha reiniciado {restarts} veces en los últimos {minutes} minutos",
    },
    container_oom: {
      text: "Se quedó sin memoria: su contenedor {container} se paró y no ha vuelto a arrancar",
    },
  },
  web_stack: {
    cannot_run: {
      text: "Los paquetes de la consola de este sistema no bastan para ejecutarla: {found}",
      hint: "Noust guarda una copia propia de ellos para un sistema así, aparte del Python del sistema. Como root, ejecuta 'noust web install': necesita red y tarda alrededor de un minuto.",
    },
    not_ours: {
      text: "{path} existe y no lo hizo Noust",
      hint: "Muévelo, o bórralo tú si nada lo necesita, y vuelve a ejecutar 'noust web install'.",
    },
    unsafe: {
      text: "{path} podría cambiarlo alguien que no es root: {reason}",
      hint: "La consola se ejecuta como root e importa lo que hay dentro, así que no se usa. Quítala con 'noust web install --remove-environment' y vuelve a crearla con 'noust web install'.",
    },
    no_pip: {
      text: "pip no está disponible para {python}, y los paquetes de la consola se instalan con él",
      hint: "Instálalo con: {command}. Después vuelve a ejecutar 'noust web install'.",
    },
    build_failed: {
      text: "No se pudieron instalar los paquetes propios de la consola para {python}",
      hint: "No se ha cambiado nada: la copia que hubiera sigue como estaba. pip necesita red (PyPI, o el índice que diga su configuración) y solo instala los ficheros que esta versión de Noust lleva en su lista, con sus hashes: rechaza un fichero con otro hash y un paquete que habría que compilar. Debajo está lo que dijo pip; vuelve a ejecutar '{command}' cuando lo arregles.",
    },
    build_incomplete: {
      text: "pip terminó, pero lo que dejó no basta: {found}",
      hint: "No se ha cambiado nada. Vuelve a ejecutar '{command}'; si se repite, ejecútalo con -v para ver qué hace pip.",
    },
    no_list: {
      text: "Esta versión de Noust no lleva lista de los paquetes de la consola para Python {python} en {machine}",
      hint: "Noust solo instala su copia propia con las versiones y los hashes que lleva, hechos para Python {pythons} en {machines}. Instala los paquetes de la consola de la distribución, o ejecuta Noust con uno de esos Python, y después vuelve a ejecutar '{command}'.",
    },
    not_the_list: {
      text: "pip terminó, pero lo que dejó no es la lista de esta versión de Noust: {found}",
      hint: "No se ha cambiado nada. Puede que una configuración de pip (pip.conf, una variable PIP_) haya añadido o retenido un paquete; vuelve a ejecutar '{command}' cuando la quites.",
    },
    busy: {
      text: "Otra ejecución está haciendo ahora los paquetes propios de la consola",
      hint: "Solo una ejecución a la vez los cambia. Espera a que acabe (tarda uno o dos minutos) y, si todavía hace falta, vuelve a ejecutar '{command}'.",
    },
    no_space: {
      text: "No hay espacio libre suficiente en {path} para hacer una copia nueva de los paquetes de la consola: quedan {free} MB y hacen falta {needed} MB",
      hint: "No se ha cambiado nada: la copia que había sigue sirviendo. Libera espacio (apt clean, registros viejos, imágenes de Docker que nadie use) y vuelve a ejecutar '{command}'.",
    },
    probe_failed: {
      text: "La consola no arranca con los paquetes que se acaban de instalar",
      hint: "No se ha cambiado nada: la copia que había sigue sirviendo. Debajo está lo que dijo la consola. Los paquetes son las versiones que lleva la lista de esta versión de Noust, así que no debería pasar: vuelve a ejecutar '{command}' y, si se repite, avísanos con lo que hay debajo.",
    },
    not_written: {
      text: "La copia nueva de los paquetes de la consola no se pudo dejar en su sitio: {reason}",
      hint: "No se ha cambiado nada: la copia que había sigue sirviendo. Arregla lo que dice el motivo ({path}) y vuelve a ejecutar '{command}'.",
    },
    no_generation: {
      text: "{name} no es una copia de los paquetes de la consola que se pueda usar",
      hint: "Haz una nueva con 'noust web install --renew'.",
    },
    restart_failed: {
      text: "La consola no volvió a arrancar con los paquetes renovados: se han puesto otra vez los anteriores y se ha reiniciado con ellos",
      hint: "La consola funciona con lo que tenía antes. Debajo está lo que dijo; el diario tiene el resto: journalctl -u {unit} -n 100. Vuelve a ejecutar 'noust web install --renew' cuando esté arreglado.",
    },
    behind: {
      text: "La consola funciona con la copia propia de Noust de sus paquetes, y la copia no es la lista que lleva esta versión de Noust: {found}",
    },
    behind_note: {
      text: "Cada versión de Noust lleva las versiones de los paquetes de la consola con las que se probó, y sus hashes; una actualización de Noust hecha desde Noust las instala, una hecha solo con el gestor de paquetes no. La renovación se prepara junto a la copia en uso y se prueba antes de sustituirla: la consola sigue funcionando mientras tanto y empieza a usar los paquetes nuevos cuando se reinicie.",
    },
    unlisted: {
      text: "se instaló sin una lista de versiones y hashes",
    },
    stale: {
      text: "La copia propia de Noust de los paquetes de la consola no se puede usar: {detail}",
      hint: "Créala de nuevo con 'noust web install'.",
    },
    not_answering_status: {
      text: "{unit} escucha en su puerto, pero una petición de la sesión de acceso se responde con {status}",
      hint: "Una consola en un sistema cuyos paquetes web son demasiado antiguos hace esto: está en marcha y no responde a nada. Como root, ejecuta 'noust web install' para darle los suyos y después 'noust web enable' otra vez. Más: journalctl -u {unit} -n 100",
    },
    not_answering_silent: {
      text: "{unit} escucha en su puerto, pero no responde a una petición de la sesión de acceso",
      hint: "Si solo va lento, espera y vuelve a probar. Si se repite, el diario dice por qué: journalctl -u {unit} -n 100. Una consola en un sistema cuyos paquetes web son demasiado antiguos también hace esto: ejecuta 'noust web install' como root y después 'noust web enable' otra vez.",
    },
    not_answering_refused: {
      text: "{unit} ocupa su puerto, pero rechaza la conexión de una petición de la sesión de acceso",
      hint: "Puede que escuche otra cosa ahí, o que la consola se haya parado ahora mismo. El diario lo dice: journalctl -u {unit} -n 100. Después ejecuta 'noust web enable' otra vez.",
    },
  },
  source: {
    host_is_this_machine: {
      text: "{host} es esta misma máquina o una dirección de la que no puede venir ningún código",
      hint: "Si la forja está de verdad en este servidor, indícalo antes: noust config set security.allow_private_hosts {host} --list",
    },
    host_not_for_team: {
      text: "{host} está dentro de la red de este servidor, y el código que elige un equipo no puede venir de ahí",
      hint: "Pide a un administrador de este servidor una de estas cosas: que cree la aplicación en tu equipo, que vuelva a guardar su origen si ya existe o que permita esa dirección para todos (noust config set security.allow_private_hosts {host} --list).",
    },
    repository_not_given: {
      text: "{repository} no existe o no deja entrar a este servidor en nombre de tu equipo",
      hint: "Comprueba primero la dirección. Si el repositorio es privado, pide a un administrador de este servidor que cree la aplicación en tu equipo o que vuelva a guardar su origen si ya existe: así el servidor usa su propio acceso a la forja. También puedes darle a una aplicación que ya exista su propia clave de despliegue o su propio token de acceso.",
    },
    server_key_refused: {
      text: "{repository} no deja entrar a este servidor con su clave SSH",
      hint: "Dale a la aplicación su propia clave de despliegue, o pide a un administrador de este servidor que añada la clave del servidor al repositorio.",
    },
    host_unresolved: {
      text: "El nombre {host} no se resuelve a ninguna dirección",
      hint: "Comprueba la dirección del repositorio.",
    },
  },
  scope: {
    upload_not_here: {
      text: "No hay ningún certificado subido con el nombre {name} que puedan usar tus aplicaciones",
      hint: "Los certificados subidos son del servidor: pide a uno de sus administradores que sirva {domain} con el que necesitas.",
    },
    push_key_taken: {
      text: "Esa clave ya se usa en este servidor, así que {domain} no puede tenerla",
      hint: "sshd usa la primera línea que tiene una clave, así que cada clave sirve a una sola aplicación. Crea una para esta (ssh-keygen -t ed25519 -f ~/.ssh/noust-{domain}) y añádela.",
    },
    node_too_old: {
      text: "Esta llamada puede cambiar el propio {node} y no solo las aplicaciones de tu equipo, y el Noust {version} que tiene no sabe distinguirlo",
      hint: "Actualiza Noust en {node} a la versión {since} o posterior. Hasta entonces, puede hacerlo un administrador de esta central.",
    },
    node_version_unknown: {
      text: "Esta llamada puede cambiar el propio {node} y no solo las aplicaciones de tu equipo, y esta central no sabe si el Noust que tiene puede distinguirlo",
      hint: "Puede a partir de la versión {since}. Un administrador de esta central puede consultar la versión con '{command}' o hacer la llamada.",
    },
    server_role: {
      text: "Esto afecta a todo el servidor, y tu rol en él no tiene el permiso '{permission}'",
      hint: "Lo que puedes hacer en un equipo vale para sus aplicaciones y sus bases de datos. Pídeselo a un administrador de este servidor.",
    },
    database_account: {
      text: "La cuenta de base de datos '{username}' no es una que puedas dar a una aplicación",
      hint: "No indiques ninguna cuenta y Noust usará la de la propia base de datos o creará una para la aplicación. Para usar esta, pídeselo a alguien que pueda leer los secretos de todo lo que abre.",
    },
    name_not_of_app: {
      text: "{name} no es un nombre de {domain}",
      hint: "Usa uno de los nombres a los que responde la aplicación, o uno por debajo de ellos que no tenga nadie. Un administrador de este servidor puede usar cualquier otro.",
    },
    port_not_here: {
      text: "El puerto {port} no es de ninguna de tus aplicaciones",
      hint: "Un sitio se dirige a un puerto en el que responde una aplicación tuya: arráncala antes, o publica el puerto en su fichero de Compose. Un administrador de este servidor puede usar cualquier otro.",
    },
    health_port_not_here: {
      text: "El puerto {port} no es uno en el que responda {domain}",
      hint: "La comprobación de arranque pregunta a la propia aplicación: arráncala antes, o publica el puerto en su fichero de Compose. Un administrador de este servidor puede usar cualquier otro.",
    },
  },
  rehearsal: {
    remote: {
      planned: {
        text: "Simulación: {server} ha dicho arriba qué haría {operation}; no se ha enviado nada que lo cambie",
      },
      no_plan: {
        text: "Simulación: {method} {path} no se ha enviado a {server}, y esa llamada no tiene un plan que mostrar en su lugar",
        hint: "Ejecútalo sin --dry-run para aplicarlo.",
      },
      no_plan_on_server: {
        text: "Simulación: {server} no ha dado un plan para {operation} ({reason}) y no se ha enviado nada que lo cambie",
        hint: "Un servidor anterior a la 4.3 no tiene planes: actualízalo, o ejecuta la orden sin --dry-run para aplicarla.",
      },
    },
    withheld: {
      text: "Un ensayo no envía ningún cambio fuera de este servidor: la petición {method} a {host} no se ha enviado",
      hint: "Ejecútalo sin --dry-run, o aplica la operación en vez de su plan, para enviarla.",
    },
  },
  web: {
    token_file_failed: {
      text: "La clave de acceso no se pudo escribir en {path}: {reason}",
      hint: "La consola está en marcha con esa clave y nadie la tiene. Vuelve a ejecutar 'noust web enable --token-file {path}' cuando se pueda escribir en la ruta: emite una clave nueva.",
    },
  },
};
