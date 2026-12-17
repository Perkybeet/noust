import type { servers as en } from "../en/servers";
import type { Catalog } from "../types";

export const servers: Catalog<typeof en> = {
  nav: {
    fleet: { keywords: "servidores nodos central vps máquinas", },
  },

  reachability: {
    locked: "Bloqueado",
  },

  fleet: {
    hub: {
      title: "Esta central no despliega nada por sí misma",
      description:
        "Es un hub: las aplicaciones, los sitios, los certificados, las bases de datos y las copias están en los servidores que gestiona. Abre uno desde su fila.",
      noServers: "Añade primero un servidor: todas las aplicaciones de un hub están en sus servidores.",
    },
  },

  settings: {
    linkedAddress: "Llama él: puerto {port} de esta central",
    testedToast: "{name} respondió en {latency} ms",
    testedDescription: "Ejecuta Noust {version}.",
    testFailedToast: "{name} no respondió",
    twoFactor: {
      title: "Activa primero la verificación en dos pasos",
      link: "Configurar la verificación en dos pasos",
    },
    monitoring: {
      paused: "Vigilancia en pausa",
      pausedWhy: "Vigilancia en pausa: {reason}",
      silentSince: "No responde desde {when}",
      downSince: "Declarado caído, sin responder desde {when}",
      pause: "Pausar la vigilancia",
      resume: "Reanudar la vigilancia",
      pauseTitle: "¿Pausar la vigilancia de {name}?",
      pauseDescription: "Mientras esté en pausa, la central no pregunta cómo está {name}, no lo cuenta como caído y nunca lo anuncia, así que un mantenimiento no dispara una alarma. Lo último que respondió sigue en pantalla. Reanúdala cuando termines.",
      pauseAction: "Pausar la vigilancia",
      reason: "Por qué",
      reasonHelp: "Se muestra junto al servidor, para que quien mire después sepa que fue a propósito.",
      pausedToast: "Vigilancia de {name} en pausa",
      resumeFailedToast: "No se pudo reanudar la vigilancia de {name}",
    },
    removeDialog: {
      description:
        "La central cierra su túnel a {name} y olvida su clave, su token y su clave de host fijada. Si {name} responde, la central revoca antes su token allí, para que la clave que queda no abra nada.",
      unreachable: "Si no se puede llegar a {name}, ejecuta esto en él, como root, para quitar la clave de la central y revocar su token:",
      unreachableUnknown: "Si no se puede llegar a {name}, Noust te dirá qué ejecutar en él para terminar.",
      action: "Quitar servidor",
      removedToast: "Se quitó {name}",
      resultTitle: "Se quitó {name}",
      resultDescription: "Lo que hizo la central, en sus propias palabras:",
    },
  },

  // -------------------------------------------------------------------------------------
  // Añadir un servidor

  add: {
    title: "Añadir un servidor",
    description: "Esta central nunca inicia sesión en él: el servidor autoriza a esta central, una vez, desde su propia terminal.",
    steps: {
      authorize: "Autorizar",
      join: "Unir",
      result: "Resultado",
    },
    next: "Ya lo ejecuté: continuar",
    name: {
      description: "Cómo llamará esta consola al servidor: de 1 a 32 letras minúsculas, dígitos y guiones, como web-2.",
      invalid: "Usa de 1 a 32 letras minúsculas, dígitos y guiones, empezando y terminando por una letra o un dígito.",
      showCommand: "Mostrar la orden",
      again: "Mostrarla de nuevo",
      keyFailed: "No se pudo preparar la clave de la central",
    },
    access: {
      label: "Esta central puede",
      description: "Lo máximo que esta central puede hacer en él. Lo aplica el servidor, pida lo que pida esta central.",
      adminHint: "Desplegar, configurar y eliminar, como en el propio servidor",
      deployHint: "Operar, actualizar y volver atrás sus aplicaciones",
      readHint: "Verlo todo, no cambiar nada",
    },
    authorize: {
      whereTitle: "Ejecútala en el otro servidor: el que estás añadiendo",
      where: "No aquí en {central}. Abre un terminal en el servidor que añades, como root, y ejecuta allí la orden de abajo.",
      intro: "En {name}, como root, ejecuta esta orden. Imprime un código de unión en una línea: cópialo para el paso siguiente.",
      commandLabel: "Orden para ejecutar en {name}",
      copy: "Copiar la orden",
      missing: "Primero ponle nombre al servidor y muestra su orden.",
      safeTitle: "Por qué es seguro",
      safeBody:
        "La clave de esta orden solo puede reenviar el puerto de la consola de {name} a esta central, desde una cuenta sin shell (noust-tunnel). No puede ejecutar nada en {name}, y {name} puede revocarla cuando quiera con noust fleet deauthorize. La central habla con {name} solo a través de su API, con un token que {name} emite y puede revocar.",
    },
    join: {
      intro: "Pega lo que imprimió la orden en {name} y dónde llega la central a su SSH.",
      codeLabel: "Código de unión",
      codeDescription:
        "Empieza por noust-join:v1: y lleva un token para la consola de {name}: trátalo como una contraseña. Se envía una vez y no se vuelve a mostrar.",
      problem: {
        empty: "Pega el código de unión que imprimió la orden en el servidor.",
        apiToken:
          "Eso es un token de API, no un código de unión. El código de unión es la línea que imprimió noust fleet authorize en el servidor y empieza por noust-join:v1:.",
        consoleToken:
          "Eso parece un token de acceso a la consola (noust_…), no un código de unión. El código de unión es la línea que imprimió noust fleet authorize en el servidor y empieza por noust-join:v1:.",
        newer: "Este código de unión es de un Noust más nuevo que esta central. Actualiza Noust en esta central y vuelve a pegarlo.",
        wrongPrefix: "Un código de unión empieza por noust-join:v1:. Copia la línea entera que imprimió noust fleet authorize en el servidor.",
        unreadable: "Empieza como un código de unión pero no se lee como tal: vuelve a copiar la línea entera, sin cortarla.",
      },
      summary: "Para {node}: su cuenta de túnel {user} en el puerto SSH {port}, su consola en el puerto {console}, Noust {version}.",
      otherCentral: "Este código se hizo para la central {central}, no para esta ({name}). El servidor lo rechazaría.",
      otherKey: "Este código se hizo para otra clave distinta de la que mostró esta central en el primer paso. Vuelve a ejecutar la orden del primer paso.",
      rootAccount:
        "Este servidor deja entrar a la central como root. Una cuenta de túnel propia (noust-tunnel, la predeterminada) es más segura: vuelve a ejecutar la orden sin --ssh-user root.",
      addressLabel: "Dirección SSH",
      addressDescription:
        "El nombre o la dirección del servidor. La cuenta y el puerto salen del código de unión; añádelos como usuario@host:puerto solo para cambiarlos.",
      addressDescriptionFrom: "El nombre o la dirección del servidor. La central se conecta como {user} en el puerto {port}, según el código de unión.",
      addressInvalid: "Escríbela como host, usuario@host o usuario@host:puerto.",
      submit: "Añadir servidor",
      elevationNote: "Añadir un servidor te pide confirmar que eres tú.",
    },
    result: {
      addedTitle: "{name} ya es parte de la flota",
      addedBody: "La central fijó su clave de host, abrió el túnel y comprobó el token.",
      status: "Estado",
      version: "Versión",
      tunnel: "Cuenta y dirección del túnel",
      access: "Esta central puede",
      accessUnknown: "Aún sin publicar",
      notReported: "Aún sin informar",
      open: "Abrir {name}",
      failedTitle: "No se pudo añadir {name}",
      twoFactorLink: "Configurar la verificación en dos pasos",
      tryAgain: "Volver al código de unión",
    },
    addedToast: "Se añadió {name}",
  },

  // -------------------------------------------------------------------------------------
  // Adding a server that dials in (behind NAT)

  link: {
    title: "Añadir un servidor tras un NAT",
    description: "Llama él a esta central, en vez de al revés: nada del servidor tiene que ser alcanzable desde fuera.",
    steps: {
      invite: "Invitar",
      code: "Código de enlace",
      result: "Resultado",
    },
    status: {
      failed: "No se pudo leer si esta central acepta servidores que llaman a ella",
    },
    notReady: {
      title: "Esta central no está preparada para servidores que llaman a ella",
      listLabel: "Lo que falta",
      run: "Prepárala desde un terminal de esta central, como root",
    },
    host: {
      label: "Dirección a la que llama el servidor",
      description: "Un nombre o una IP que llegue al SSH de esta central desde la red del servidor, como nas.example.com.",
      invalid: "Usa un nombre de host como nas.example.com, o una dirección IP.",
    },
    ports: {
      label: "Puertos",
      ssh: "Puerto SSH",
      sshHelp: "El puerto en el que escucha el sshd de esta central. Vacío deja {port}.",
      link: "Puerto del enlace",
      linkHelp: "El puerto de loopback de esta central en el que escucha el enlace del servidor. Vacío le da uno libre.",
      invalid: "Usa un puerto de 1 a 65535 para SSH y de 1024 a 65535 para el enlace.",
    },
    showCommand: "Mostrar el comando",
    again: "Mostrarlo de nuevo",
    inviteFailed: "No se pudo invitar al servidor",
    command: {
      whereTitle: "Ejecútalo en el otro servidor: el que estás añadiendo",
      where: "No aquí, en {central}. Abre un terminal en el servidor que añades, como root, y ejecuta allí el comando de abajo.",
      intro: "En {name}, como root, ejecuta este comando. Mantiene abierta una conexión con esta central e imprime un código de enlace en una línea: cópialo para el paso siguiente.",
      label: "Comando que ejecutar en {name}",
      copy: "Copiar el comando",
      hostKey: "Lleva la clave de host SSH de esta central, que {name} fija: {fingerprint}. Compárala con ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub aquí.",
      expires: "Válida hasta {when}.",
      missing: "Pon nombre al servidor, di a qué dirección llama y muestra antes su comando.",
      safeTitle: "Por qué es seguro",
      safeBody:
        "La clave que crea solo puede escuchar en un puerto de loopback de esta central, desde una cuenta sin shell (noust-link): no puede ejecutar nada aquí. {name} no obtiene ninguna shell en esta central ni esta central en {name}: habla con {name} solo por su API, con un token que {name} emite y puede revocar con noust fleet unlink.",
    },
    code: {
      intro: "Pega lo que imprimió el comando en {name}.",
      label: "Código de enlace",
      description: "Empieza por noust-link:v1: y lleva un token de la consola de {name}: trátalo como una contraseña. Se envía una vez y no se vuelve a mostrar.",
      problem: {
        empty: "Pega el código de enlace que imprimió el comando en el servidor.",
        joinCode: "Eso es un código de unión, para un servidor al que esta central llega por SSH. El código de enlace es la línea que imprimió noust fleet link en el servidor, que empieza por noust-link:v1:.",
        apiToken: "Eso es un token de API, no un código de enlace. El código de enlace es la línea que imprimió noust fleet link en el servidor, que empieza por noust-link:v1:.",
        consoleToken: "Eso parece un token de acceso a la consola (noust_…), no un código de enlace. El código de enlace es la línea que imprimió noust fleet link en el servidor, que empieza por noust-link:v1:.",
        newer: "Este código de enlace es de un Noust más nuevo que esta central. Actualiza Noust en esta central y vuelve a pegarlo.",
        wrongPrefix: "Un código de enlace empieza por noust-link:v1:. Copia la línea entera que imprimió noust fleet link en el servidor.",
        unreadable: "Empieza como un código de enlace pero no se lee como tal: copia la línea entera de nuevo, sin cortarla.",
      },
      summary: "Para {node}: su consola en el puerto {console}, Noust {version}.",
      otherNode: "Este código es de un servidor llamado {node}, no {name}. Esta central lo rechazaría.",
      otherCentral: "Este código se hizo para la central {central}, no para esta ({name}). Esta central lo rechazaría.",
      waiting: "Esperando a que {name} se conecte: puede tardar hasta 30 segundos.",
      submit: "Añadir servidor",
      elevationNote: "Añadir un servidor te pide confirmar que eres tú.",
    },
    result: {
      tryAgain: "Volver al código de enlace",
    },
    addedToast: "{name} añadido",
  },

  // -------------------------------------------------------------------------------------
  // Los secretos sellados de la central

  lock: {
    description:
      "Sus secretos están sellados en reposo: las claves y los tokens que llegan a tus servidores están cifrados con una frase de paso que no se guarda en ningún sitio. Hasta que los desbloquees, nada llega a los servidores.",
    passphraseLabel: "Frase de paso",
    unlock: "Desbloquear",
    wrongPassphrase: "Esa frase de paso no abre los secretos de esta central. Revísala y vuelve a intentarlo.",
    failedTitle: "No se pudo desbloquear la central",
    continueLocked: "Continuar sin desbloquear",
    continueNote: "La consola sigue funcionando en esta máquina; sus servidores quedan fuera de alcance hasta que la desbloquees.",
    lostPassphrase: "Nadie puede recuperar una frase de paso perdida. Sin ella, hay que volver a autorizar todos los servidores.",
    unlockedToast: "Desbloqueada: los servidores vuelven a estar al alcance",
    bannerTitle: "Esta central está bloqueada",
    bannerDescription: "Sus servidores están fuera de alcance hasta que desbloquees sus secretos sellados.",
    bannerAction: "Desbloquear",
    dialogTitle: "Desbloquear esta central",
  },

  central: {
    documentTitle: "Ajustes de la central",
    fromTerminal: "Desde un terminal en la central",
    identity: {
      title: "Esta central",
      description: "El Noust que gestiona la flota, y lo que hace por sí mismo.",
      role: "Rol",
      roleServer: "Gestiona servidores y despliega aplicaciones por sí misma",
      roleHub: "Un hub: gestiona servidores, no despliega nada por sí mismo",
      servers: "Servidores",
      serverCount: { one: "{count} servidor", other: "{count} servidores" },
    },
    seal: {
      title: "Secretos sellados",
      description: "Las claves y los tokens que llegan a tus servidores, cifrados con una frase de paso que no se guarda en ningún sitio.",
      locked: "Bloqueada",
      unlocked: "Desbloqueada",
      notSealed: "Sin sellar",
      unlockedBody:
        "Sellados y desbloqueados desde el último arranque de esta central: sus servidores están a su alcance. Tras reiniciarse pide de nuevo la frase de paso.",
      notSealedBody:
        "Las claves y los tokens solo los protegen los permisos de archivo de la máquina. Séllalos para que no se puedan leer si alguien copia el disco de esta máquina.",
    },
  },

  // -------------------------------------------------------------------------------------
  // Lo que un servidor no puede hacer, al llegar con una dirección escrita o guardada (`FeatureUnavailable`)

  unavailable: {
    title: "No disponible en {server}",
    hint: "Elige otro servidor en el selector para abrir {section} allí.",
    hintAlone: "Añade un servidor a esta central y {section} estará allí.",
    addServer: "Añadir un servidor",
    seeAll: "Verlo en todos los servidores",
    open: "Abrir {section}",
  },

  // Lo que es de la máquina donde corre la central, al llegar con un servidor elegido por una dirección guardada (`OwnMachineOnly`, ítem 213)

  ownMachine: {
    title: "Esta página es de {central}, no de {server}",
    description: "Es donde se le dice a una central que despliegue en el Docker de la máquina en la que corre. {server} es un servidor aparte, así que aquí no se activa ni se desactiva nada para él.",
    open: "Abrirla en {central}",
    back: "Volver a {section} en {server}",
  },

  // Un hub

  hub: {
    refusedTitle: "No disponible en un hub",
    refusedHint: "Esta central es un hub: no despliega nada. Abre un servidor de la flota y hazlo allí.",
  },
};
