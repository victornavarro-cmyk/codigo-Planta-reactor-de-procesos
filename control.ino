// =============================================================================
// Control manual y en cascada de 3 niveles - PLC M-Duino 21+ / 21+ GPRS
// Entorno: Arduino IDE (placa Industrial Shields M-Duino 21+ / 21+ GPRS)
//
// Descripcion de la arquitectura de control:
//   La variable manipulada del control en cascada es la apertura de
//   la valvula controladora de flujo (FCV) en A0.5 (0..100 % -> 1..5 V), la
//   cual regula el paso de agua caliente hacia la chaqueta del reactor.
//
//   1) Modo MANUAL:
//      Permite fijar directamente la apertura (0..100 %) de la valvula FCV
//      en A0.5 mientras se monitorean los tres sensores (AT, TT1 y TT2).
//
//   2) Modo CASCADA (3 niveles encadenados):
//      Unicamente se ingresa manualmente el setpoint de concentracion (SP_AT).
//      Las consignas de los lazos intermedio e interno se calculan en cascada:
//
//      - Lazo 3 (Externo):
//          * Salida de planta (PV): concentracion AT en I0.10 (pin I0_10).
//            AT estimada desde TT1: 424.885 * (1 + 0.02 * (TT1 - 25)), entre 300 y 800 ppm.
//          * Referencia: SP_AT (unico setpoint ingresado por el operador).
//          * Salida del PID externo -> consigna SP_TT1 para el lazo intermedio.
//
//      - Lazo 2 (Intermedio):
//          * Salida de planta (PV): temperatura TT1 en I0.12 (pin I0_12).
//            Conversion: TT1 (°C) = V_I0_12 * 15.57 - 67.68
//          * Referencia: SP_TT1 (calculada por el lazo externo).
//          * Salida del PID intermedio -> consigna SP_TT2 para el lazo interno.
//
//      - Lazo 1 (Interno):
//          * Salida de planta (PV): temperatura de chaqueta TT2 en I0.11 (I0_11).
//            Conversion: TT2 (°C) = V_I0_11 * 14.82 - 63.40
//          * Referencia: SP_TT2 (calculada por el lazo intermedio).
//          * Salida del PID interno -> apertura FCV (0..100 % -> 1..5 V en A0.5).
//
// Requisitos de hardware:
//   - Alimentar el PLC con fuente de 12/24 Vdc (solo por USB el ADC y la salida
//     0-10 V no funcionan).
//   - Colocar el interruptor DIP de la zona A correspondiente a A0.5 en modo
//     analogico.
//
// Uso desde el Monitor Serie de Arduino IDE (115200 baudios, NL o NL+CR):
//   - En modo MANUAL: enviar 0..100 (ej: 0, 25.5, 100) para fijar apertura FCV.
//   - m                          -> Cambiar a modo MANUAL.
//   - c                          -> Cambiar a modo CASCADA (3 niveles).
//   - sp <valor>                 -> Fijar el setpoint de concentracion AT.
//   - pid <1|2|3> <kp> <ki> <kd> -> Ajustar ganancias (1=Int, 2=Med, 3=Ext).
//   - t                          -> Activar/pausar telemetria periodica (1 s).
//   - s                          -> Mostrar estado completo.
//   - h / ?                      -> Mostrar ayuda.
// =============================================================================

#include <Arduino.h>
#include <ctype.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

// ---------------------------------------------------------------- Pines y hardware

static const uint8_t PIN_VALVULA_FCV = A0_5;   // Unica variable manipulada (1-5 V)
static const uint8_t PIN_SENSOR_TT2  = I0_11;  // PV lazo interno (chaqueta)
static const uint8_t PIN_SENSOR_TT1  = I0_12;  // PV lazo intermedio
static const uint8_t PIN_SENSOR_AT   = I0_10;  // PV lazo externo (concentracion)
struct SalidaDiscreta {
  const char *nombre;
  uint8_t pin;
  bool activa;
};
static SalidaDiscreta salidas[] = {
  {"SV2", Q0_1, false}, {"PP1", Q0_2, false}, {"PP2", Q0_3, false}
};
static const unsigned long BAUD_SERIE = 115200UL;

// Salida analogica M-Duino (0-10 V mediante PWM de 8 bits)
static const float SALIDA_DAC_MAX_V = 10.0f;
static const uint8_t PWM_MAX = 255;

// Rango electrico de la valvula FCV (1-5 V)
static const float VALVULA_V_MIN = 1.0f;  // 0 % apertura
static const float VALVULA_V_MAX = 5.0f;  // 100 % apertura
static const float APERTURA_MIN_PCT = 0.0f;
static const float APERTURA_MAX_PCT = 100.0f;

// Entrada analogica M-Duino (ADC 10 bits, 0-10 V nominal)
static const float ADC_MAX_V = 10.0f;
static const uint16_t ADC_MAX_CUENTAS = 1023;
static const uint8_t ADC_MUESTRAS_PROMEDIO = 16;

// Conversiones lineales desde voltaje (V):
//   TT2 (I0.11): T  = V * 14.82 - 63.40
//   TT1 (I0.12): T  = V * 15.57 - 67.68
//   AT  (I0.10): AT = V * 576.99 - 93.35
static const float TT2_PENDIENTE = 14.82f;
static const float TT2_OFFSET    = 63.40f;
static const float TT1_PENDIENTE = 15.57f;
static const float TT1_OFFSET    = 67.68f;
static const float AT_PENDIENTE  = 576.99f;
static const float AT_OFFSET     = 93.35f;

// Temporizacion no bloqueante
static const unsigned long PERIODO_CONTROL_MS    = 200UL;   // 5 Hz
static const unsigned long PERIODO_TELEMETRIA_MS = 1000UL;  // 1 Hz
static const uint8_t TAM_BUFFER_SERIE = 64;

// Modos de operacion
static const uint8_t MODO_MANUAL  = 0;
static const uint8_t MODO_CASCADA = 1;

// Limites de seguridad de los lazos en cascada
static const float SP_AT_MIN             = 300.0f;
static const float SP_AT_MAX             = 800.0f;
static const float PID_EXTERNO_OUT_MIN_C = 20.0f;  // SP_TT1 min (°C)
static const float PID_EXTERNO_OUT_MAX_C = 50.0f;  // SP_TT1 max (°C)
static const float PID_MEDIO_OUT_MIN_C   = 20.0f;  // SP_TT2 min (°C)
static const float PID_MEDIO_OUT_MAX_C   = 55.0f;  // SP_TT2 max (°C)

// ---------------------------------------------------------------- Controlador PID

struct ControladorPID {
  float kp;
  float ki;
  float kd;
  float salidaMin;
  float salidaMax;
  float integral;
  float pvAnterior;
  bool inicializado;

  void configurar(float p, float i, float d, float minOut, float maxOut) {
    kp = p;
    ki = i;
    kd = d;
    salidaMin = minOut;
    salidaMax = maxOut;
    reiniciar();
  }

  void reiniciar() {
    integral = 0.0f;
    pvAnterior = 0.0f;
    inicializado = false;
  }

  // PID paralelo con transferencia sin saltos (bumpless), derivada sobre la
  // medicion (evita picos al cambiar la referencia) y anti-windup condicional.
  float calcular(float setpoint, float pv, float dtSeg, float salidaActual) {
    if (dtSeg <= 0.0f) return salidaActual;

    float error = setpoint - pv;
    if (!inicializado) {
      float base = constrain(salidaActual, salidaMin, salidaMax);
      integral = base - kp * error;
      pvAnterior = pv;
      inicializado = true;
      return base;
    }

    float propDer = kp * error - kd * (pv - pvAnterior) / dtSeg;
    pvAnterior = pv;

    float integralPropuesta = integral + ki * error * dtSeg;
    float total = propDer + integralPropuesta;

    // Limitar el incremento a la distancia restante hasta la saturación.
    // Si la acción P+D ya satura, permitir únicamente la desaturación.
    float incremento = integralPropuesta - integral;
    float actual = propDer + integral;
    if (incremento > 0 && actual < salidaMax) {
      integral += min(incremento, salidaMax - actual);
    } else if (incremento < 0 && actual > salidaMin) {
      integral += max(incremento, salidaMin - actual);
    }
    return constrain(propDer + integral, salidaMin, salidaMax);
  }
};

// ---------------------------------------------------------------- Estado global

static uint8_t modoActual = MODO_MANUAL;
static bool telemetriaActiva = true;

// Actuador del control continuo: valvula FCV en A0.5
static float aperturaActualPct = 0.0f;
static float voltajeSalidaV    = VALVULA_V_MIN;
static uint8_t pwmActual       = 0;

// Mediciones fisicas de los tres sensores
static float voltajeTT2_V    = 0.0f;
static float tempTT2_C       = 0.0f;
static float voltajeTT1_V    = 0.0f;
static float tempTT1_C       = 0.0f;
static float voltajeAT_V     = 0.0f;
static float concentracionAT = 0.0f;

// Unico setpoint manual (SP_AT); SP_TT1 y SP_TT2 los calculan los PID maestros
static float spConcentracionAT = 424.885f;
static float spTempTT1_C       = 35.0f;
static float spTempTT2_C       = 35.0f;

// Cadena de 3 lazos PID en cascada:
//   [3] Externo:    SP_AT  vs AT  (I0.10) -> SP_TT1
//   [2] Intermedio: SP_TT1 vs TT1 (I0.12) -> SP_TT2
//   [1] Interno:    SP_TT2 vs TT2 (I0.11) -> apertura FCV (A0.5)
static ControladorPID pidExterno;
static ControladorPID pidMedio;
static ControladorPID pidInterno;

// Temporizadores y recepcion serie
static unsigned long ultimoControlMs    = 0;
static unsigned long ultimaTelemetriaMs = 0;

static char bufferSerie[TAM_BUFFER_SERIE];
static uint8_t indiceBuffer = 0;
static bool descartandoLinea = false;

// ---------------------------------------------------------------- E/S analogicas

static float limitarApertura(float porcentaje) {
  if (porcentaje < APERTURA_MIN_PCT) return APERTURA_MIN_PCT;
  if (porcentaje > APERTURA_MAX_PCT) return APERTURA_MAX_PCT;
  return porcentaje;
}

static float aperturaAVoltaje(float porcentaje) {
  float pct = limitarApertura(porcentaje);
  return VALVULA_V_MIN + (pct / 100.0f) * (VALVULA_V_MAX - VALVULA_V_MIN);
}

static uint8_t voltajeAPwm(float voltaje) {
  if (voltaje <= 0.0f) return 0;
  if (voltaje >= SALIDA_DAC_MAX_V) return PWM_MAX;
  float cuenta = (voltaje / SALIDA_DAC_MAX_V) * (float)PWM_MAX;
  return (uint8_t)(cuenta + 0.5f);
}

static void aplicarAperturaValvula(float porcentaje) {
  aperturaActualPct = limitarApertura(porcentaje);
  voltajeSalidaV = aperturaAVoltaje(aperturaActualPct);
  pwmActual = voltajeAPwm(voltajeSalidaV);
  analogWrite(PIN_VALVULA_FCV, pwmActual);
}

static float leerVoltajeAnalogico(uint8_t pin, uint8_t muestras) {
  // Descarta la primera lectura tras cambiar de canal en el multiplexor del ADC
  analogRead(pin);
  uint32_t suma = 0;
  for (uint8_t i = 0; i < muestras; i++) {
    suma += (uint16_t)analogRead(pin);
  }
  float rawPromedio = (float)suma / (float)muestras;
  return rawPromedio * (ADC_MAX_V / (float)ADC_MAX_CUENTAS);
}

static float convertirEscala(float voltaje, float pendiente, float offset) {
  return voltaje * pendiente - offset;
}

static void actualizarSensores() {
  voltajeTT2_V = leerVoltajeAnalogico(PIN_SENSOR_TT2, ADC_MUESTRAS_PROMEDIO);
  tempTT2_C = convertirEscala(voltajeTT2_V, TT2_PENDIENTE, TT2_OFFSET);

  voltajeTT1_V = leerVoltajeAnalogico(PIN_SENSOR_TT1, ADC_MUESTRAS_PROMEDIO);
  tempTT1_C = convertirEscala(voltajeTT1_V, TT1_PENDIENTE, TT1_OFFSET);

  voltajeAT_V = leerVoltajeAnalogico(PIN_SENSOR_AT, ADC_MUESTRAS_PROMEDIO);
  float ppm = (voltajeAT_V*865.48) - 140.03;
  concentracionAT = constrain(ppm, 300.0f, 800.0f);
}

// ---------------------------------------------------------------- Logica de control

static void reiniciarPids() {
  pidExterno.reiniciar();
  pidMedio.reiniciar();
  pidInterno.reiniciar();
}

static void cambiarModo(uint8_t nuevoModo) {
  if (nuevoModo == modoActual) return;
  modoActual = nuevoModo;
  reiniciarPids();
  if (modoActual == MODO_CASCADA) {
    for (auto &salida : salidas) {
      if (strcmp(salida.nombre, "PP2") == 0) {
        salida.activa = true;
        digitalWrite(salida.pin, HIGH);
      }
    }
    spTempTT1_C = constrain(tempTT1_C, PID_EXTERNO_OUT_MIN_C, PID_EXTERNO_OUT_MAX_C);
    spTempTT2_C = constrain(tempTT2_C, PID_MEDIO_OUT_MIN_C, PID_MEDIO_OUT_MAX_C);
  }
  Serial.print(F("Modo cambiado a: "));
  Serial.println(modoActual == MODO_CASCADA ? F("CASCADA (3 niveles)") : F("MANUAL"));
}

static void ejecutarPasoControl(float dtSeg) {
  actualizarSensores();

  if (modoActual != MODO_CASCADA) {
    return;
  }

  // Lazo 3 (Externo): SP_AT (manual) vs AT (I0.10) -> SP_TT1
  spTempTT1_C = pidExterno.calcular(spConcentracionAT, concentracionAT, dtSeg, spTempTT1_C);

  // Lazo 2 (Intermedio): SP_TT1 (del externo) vs TT1 (I0.12) -> SP_TT2
  spTempTT2_C = pidMedio.calcular(spTempTT1_C, tempTT1_C, dtSeg, spTempTT2_C);

  // Lazo 1 (Interno): SP_TT2 (del intermedio) vs TT2 (I0.11) -> apertura FCV (A0.5)
  float nuevaApertura = pidInterno.calcular(spTempTT2_C, tempTT2_C, dtSeg, aperturaActualPct);
  aplicarAperturaValvula(nuevaApertura);
}

// ---------------------------------------------------------------- Interfaz serie

static void imprimirTelemetriaLinea() {
  Serial.print(modoActual == MODO_CASCADA ? F("[CASCADA] ") : F("[MANUAL]  "));
  Serial.print(F("AT(TT1)="));
  Serial.print(concentracionAT, 2);
  Serial.print(F(" (SP="));
  Serial.print(spConcentracionAT, 2);
  Serial.print(F(") | TT1(I0.12)="));
  Serial.print(tempTT1_C, 2);
  if (modoActual == MODO_CASCADA) {
    Serial.print(F(" C (SP="));
    Serial.print(spTempTT1_C, 2);
    Serial.print(')');
  } else {
    Serial.print(F(" C"));
  }
  Serial.print(F(" | TT2(I0.11)="));
  Serial.print(tempTT2_C, 2);
  if (modoActual == MODO_CASCADA) {
    Serial.print(F(" C (SP="));
    Serial.print(spTempTT2_C, 2);
    Serial.print(')');
  } else {
    Serial.print(F(" C"));
  }
  Serial.print(F(" | FCV(A0.5)="));
  Serial.print(aperturaActualPct, 2);
  Serial.print(F(" % ("));
  Serial.print(voltajeSalidaV, 3);
  Serial.print(F(" V) |"));
  for (const auto &salida : salidas) {
    Serial.print(' ');
    Serial.print(salida.nombre);
    Serial.print('=');
    Serial.print(salida.activa ? 1 : 0);
  }
  Serial.println();
}

static void imprimirGainsLazo(const __FlashStringHelper *nombre, float kp, float ki, float kd, float sp, bool activo) {
  Serial.print(nombre);
  Serial.print(F(" | SP="));
  if (activo) {
    Serial.print(sp, 2);
  } else {
    Serial.print(F("-- (auto en cascada)"));
  }
  Serial.print(F(" | Kp="));
  Serial.print(kp, 4);
  Serial.print(F(" Ki="));
  Serial.print(ki, 4);
  Serial.print(F(" Kd="));
  Serial.println(kd, 4);
}

static void imprimirEstado() {
  bool enCascada = (modoActual == MODO_CASCADA);
  Serial.println(F("\n--- Estado del Controlador ---"));
  Serial.print(F("Modo: "));
  Serial.print(enCascada ? F("CASCADA (3 niveles)") : F("MANUAL"));
  Serial.print(F(" | Telemetria: "));
  Serial.println(telemetriaActiva ? F("ON") : F("OFF"));

  Serial.print(F("Sensor AT  (I0.10, externo):    "));
  Serial.print(voltajeAT_V, 3);
  Serial.print(F(" V -> "));
  Serial.print(F("ppm estimada desde TT1: "));
  Serial.println(concentracionAT, 2);

  Serial.print(F("Sensor TT1 (I0.12, intermedio): "));
  Serial.print(voltajeTT1_V, 3);
  Serial.print(F(" V -> "));
  Serial.print(tempTT1_C, 2);
  Serial.println(F(" C"));

  Serial.print(F("Sensor TT2 (I0.11, interno):    "));
  Serial.print(voltajeTT2_V, 3);
  Serial.print(F(" V -> "));
  Serial.print(tempTT2_C, 2);
  Serial.println(F(" C"));

  Serial.print(F("Valvula FCV (A0.5, actuador):   "));
  Serial.print(aperturaActualPct, 2);
  Serial.print(F(" % -> "));
  Serial.print(voltajeSalidaV, 3);
  Serial.print(F(" V (PWM "));
  Serial.print(pwmActual);
  Serial.println(F("/255)"));

  imprimirGainsLazo(F("  Lazo 3 (Externo    AT  -> SP_TT1)"), pidExterno.kp, pidExterno.ki, pidExterno.kd, spConcentracionAT, true);
  imprimirGainsLazo(F("  Lazo 2 (Intermedio TT1 -> SP_TT2)"), pidMedio.kp,   pidMedio.ki,   pidMedio.kd,   spTempTT1_C, enCascada);
  imprimirGainsLazo(F("  Lazo 1 (Interno    TT2 -> FCV)   "), pidInterno.kp, pidInterno.ki, pidInterno.kd, spTempTT2_C, enCascada);
}

static void imprimirAyuda() {
  Serial.println(F("\n=== Control Manual + Cascada 3 Niveles (M-Duino 21+) ==="));
  Serial.println(F("  0..100                      Fija apertura FCV (%) en modo MANUAL"));
  Serial.println(F("  m / c                       Cambia a modo MANUAL (m) o CASCADA (c)"));
  Serial.println(F("  sp <valor>                  Fija el unico SP manual: concentracion AT"));
  Serial.println(F("  pid <1|2|3> <kp> <ki> <kd>  Ajusta ganancias (1=Interno, 2=Medio, 3=Externo)"));
  Serial.println(F("  out <SV2|PP1|PP2> <0|1>      Mando discreto en MANUAL"));
  Serial.println(F("  t                           Activa o pausa telemetria cada 1 s"));
  Serial.println(F("  s                           Muestra estado completo"));
  Serial.println(F("  h / ?                       Muestra esta ayuda"));
}

static bool parsearNumero(char *texto, float *salida) {
  while (*texto != '\0' && isspace((unsigned char)*texto)) texto++;
  if (*texto == '\0') return false;

  for (char *p = texto; *p != '\0'; p++) {
    if (*p == ',') *p = '.';
  }

  char *fin = NULL;
  float valor = (float)strtod(texto, &fin);
  if (fin == texto) return false;

  while (*fin != '\0' && isspace((unsigned char)*fin)) fin++;
  if (*fin == '%') {
    fin++;
    while (*fin != '\0' && isspace((unsigned char)*fin)) fin++;
  }
  if (*fin != '\0' || !isfinite(valor)) return false;

  *salida = valor;
  return true;
}

static uint8_t dividirTokens(char *linea, char *tokens[], uint8_t maxTokens) {
  uint8_t n = 0;
  char *p = linea;
  while (*p != '\0' && n < maxTokens) {
    while (*p != '\0' && isspace((unsigned char)*p)) p++;
    if (*p == '\0') break;
    tokens[n++] = p;
    while (*p != '\0' && !isspace((unsigned char)*p)) p++;
    if (*p != '\0') {
      *p = '\0';
      p++;
    }
  }
  return n;
}

static void aplicarGananciasNivel(uint8_t nivel, float kp, float ki, float kd) {
  if (kp < 0.0f || ki < 0.0f || kd < 0.0f) {
    Serial.println(F("Error: Kp, Ki y Kd deben ser >= 0."));
    return;
  }
  if (nivel <= 2 && kd != 0.0f) {
    Serial.println(F("Error: PI 1 y PI 2 requieren Kd=0."));
    return;
  }
  if (nivel == 1) {
    pidInterno.reiniciar();
    pidInterno.kp = kp; pidInterno.ki = ki; pidInterno.kd = kd;
  } else if (nivel == 2) {
    pidMedio.reiniciar();
    pidMedio.kp = kp; pidMedio.ki = ki; pidMedio.kd = kd;
  } else if (nivel == 3) {
    pidExterno.reiniciar();
    pidExterno.kp = kp; pidExterno.ki = ki; pidExterno.kd = kd;
  } else {
    Serial.println(F("Error: nivel PID invalido (use 1=Interno, 2=Medio o 3=Externo)."));
    return;
  }
  Serial.print(F("Ganancias actualizadas en lazo "));
  Serial.println(nivel);
}

static void procesarComando(char *linea) {
  while (*linea != '\0' && isspace((unsigned char)*linea)) linea++;
  size_t len = strlen(linea);
  while (len > 0 && isspace((unsigned char)linea[len - 1])) {
    linea[--len] = '\0';
  }
  if (len == 0) return;

  float valorDirecto = 0.0f;
  if (parsearNumero(linea, &valorDirecto)) {
    if (modoActual != MODO_MANUAL) {
      Serial.println(F("Modo CASCADA activo. Envie 'm' para manual o 'sp <val>' para concentracion AT."));
      return;
    }
    if (valorDirecto < APERTURA_MIN_PCT || valorDirecto > APERTURA_MAX_PCT) {
      Serial.println(F("Error: la apertura debe estar entre 0 y 100 %."));
      return;
    }
    aplicarAperturaValvula(valorDirecto);
    imprimirTelemetriaLinea();
    return;
  }

  char *tokens[6];
  uint8_t numTokens = dividirTokens(linea, tokens, 6);
  if (numTokens == 0) return;

  for (char *p = tokens[0]; *p != '\0'; p++) {
    *p = (char)tolower((unsigned char)*p);
  }

  if (strcmp(tokens[0], "h") == 0 || strcmp(tokens[0], "?") == 0) {
    imprimirAyuda();
  } else if (strcmp(tokens[0], "s") == 0) {
    actualizarSensores();
    imprimirEstado();
  } else if (strcmp(tokens[0], "t") == 0) {
    telemetriaActiva = !telemetriaActiva;
    Serial.print(F("Telemetria periodica: "));
    Serial.println(telemetriaActiva ? F("ON") : F("OFF"));
  } else if (strcmp(tokens[0], "m") == 0 || strcmp(tokens[0], "manual") == 0) {
    cambiarModo(MODO_MANUAL);
  } else if (strcmp(tokens[0], "c") == 0 || strcmp(tokens[0], "cascada") == 0) {
    cambiarModo(MODO_CASCADA);
  } else if (strcmp(tokens[0], "out") == 0) {
    if (numTokens != 3 ||
        (strcmp(tokens[2], "0") != 0 && strcmp(tokens[2], "1") != 0)) {
      Serial.println(F("Error: use out <SV2|PP1|PP2> <0|1>."));
      return;
    }
    if (modoActual == MODO_CASCADA && strcmp(tokens[1], "PP2") == 0) {
      Serial.println(F("Error: PP2 en automatico."));
      return;
    }
    for (auto &salida : salidas) {
      if (strcmp(tokens[1], salida.nombre) == 0) {
        salida.activa = tokens[2][0] == '1';
        digitalWrite(salida.pin, salida.activa ? HIGH : LOW);
        imprimirTelemetriaLinea();
        return;
      }
    }
    Serial.println(F("Error: salida desconocida."));
  } else if (strcmp(tokens[0], "sp") == 0) {
    if (numTokens != 2) {
      Serial.println(F("En cascada de 3 niveles solo se ingresa SP_AT. Uso: sp <valor>"));
      return;
    }
    float spVal = 0.0f;
    if (!parsearNumero(tokens[1], &spVal)) {
      Serial.println(F("Error: valor de SP_AT invalido."));
      return;
    }
    if (spVal < SP_AT_MIN || spVal > SP_AT_MAX) {
      Serial.println(F("Error: SP_AT fuera de rango (300..800)."));
      return;
    }
    spConcentracionAT = spVal;
    Serial.print(F("Setpoint de concentracion SP_AT = "));
    Serial.println(spConcentracionAT, 2);
  } else if (strcmp(tokens[0], "pid") == 0 && numTokens == 5) {
    float n = 0.0f;
    if (!parsearNumero(tokens[1], &n) || (n != 1.0f && n != 2.0f && n != 3.0f)) {
      Serial.println(F("Uso: pid <1|2|3> <kp> <ki> <kd>"));
      return;
    }
    float kp = 0.0f, ki = 0.0f, kd = 0.0f;
    if (!parsearNumero(tokens[2], &kp) ||
        !parsearNumero(tokens[3], &ki) ||
        !parsearNumero(tokens[4], &kd)) {
      Serial.println(F("Error: ganancias PID invalidas."));
      return;
    }
    aplicarGananciasNivel((uint8_t)n, kp, ki, kd);
  } else {
    Serial.println(F("Comando no reconocido. Envie 'h' para ayuda."));
  }
}

static void leerSerieNoBloqueante() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r' || c == '\n') {
      if (descartandoLinea) {
        Serial.println(F("Error: comando demasiado largo."));
        descartandoLinea = false;
        indiceBuffer = 0;
      } else if (indiceBuffer > 0) {
        bufferSerie[indiceBuffer] = '\0';
        procesarComando(bufferSerie);
        indiceBuffer = 0;
      }
    } else if (descartandoLinea) {
      // Espera fin de linea
    } else if (indiceBuffer < (TAM_BUFFER_SERIE - 1)) {
      bufferSerie[indiceBuffer++] = c;
    } else {
      descartandoLinea = true;
      indiceBuffer = 0;
    }
  }
}

// ---------------------------------------------------------------- Arduino

void setup() {
  for (const auto &salida : salidas) {
    digitalWrite(salida.pin, LOW);
    pinMode(salida.pin, OUTPUT);
  }
  pinMode(PIN_VALVULA_FCV, OUTPUT);
  pinMode(PIN_SENSOR_TT2, INPUT);
  pinMode(PIN_SENSOR_TT1, INPUT);
  pinMode(PIN_SENSOR_AT, INPUT);

  // Estado inicial seguro: modo MANUAL con valvula cerrada (0 % -> 1.00 V en A0.5)
  aplicarAperturaValvula(0.0f);

  // Configuracion inicial de los 3 lazos PID en cascada
  pidExterno.configurar(0.01f, 0.001f, 0.0f, PID_EXTERNO_OUT_MIN_C, PID_EXTERNO_OUT_MAX_C);
  pidMedio.configurar(  0.5f,  0.01f, 0.0f, PID_MEDIO_OUT_MIN_C,   PID_MEDIO_OUT_MAX_C);
  pidInterno.configurar(2.0f,  0.05f, 0.0f, APERTURA_MIN_PCT,      APERTURA_MAX_PCT);

  Serial.begin(BAUD_SERIE);
  while (!Serial) {}

  actualizarSensores();
  ultimoControlMs = millis();
  ultimaTelemetriaMs = ultimoControlMs;

  imprimirAyuda();
  imprimirEstado();
}

void loop() {
  leerSerieNoBloqueante();

  unsigned long ahoraMs = millis();
  if (ahoraMs - ultimoControlMs >= PERIODO_CONTROL_MS) {
    float dtSeg = (float)(ahoraMs - ultimoControlMs) / 1000.0f;
    ultimoControlMs = ahoraMs;
    ejecutarPasoControl(dtSeg);
  }

  if (telemetriaActiva && (ahoraMs - ultimaTelemetriaMs >= PERIODO_TELEMETRIA_MS)) {
    ultimaTelemetriaMs = ahoraMs;
    imprimirTelemetriaLinea();
  }
}
