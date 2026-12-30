# Segmentos propios en el iGPSPORT iGS630S

Con la aplicación oficial de iGPSPORT solo se pueden crear segmentos a partir de una salida ya grabada. Con este programa se cargan también los de sitios por los que todavía no se ha pasado.

Se parte de un GPX o un FIT, que se convierte en el ordenador y se manda al GPS por Bluetooth. Luego, al llegar al inicio, el segmento salta solo y se compite contra el tiempo que se le haya puesto.

## Antes de nada

Esto no es oficial ni tiene nada que ver con iGPSPORT o con Strava. Solo se ha probado en un iGS630S y con Windows. Si se detecta otro modelo, el programa avisa y pregunta si se quiere seguir.

No se borra nada del GPS, pero se recomienda hacer antes una copia de la carpeta de segmentos. Se usa bajo la responsabilidad de cada uno.

El programa no se conecta a internet ni guarda datos de nadie.

## Instalación

Se necesita [Python](https://www.python.org/downloads/) 3.10 o posterior. Una vez instalado, se abre una consola y se ejecuta esto (solo la primera vez):

```
py -m pip install bleak
```

Después se descarga `enviar_segmento_gps.py` y se mete en una carpeta cualquiera.

## De dónde sacar los segmentos

- En [doogal](https://www.doogal.co.uk/strava) se pueden obtener segmentos de Strava y descargar en GPX. No incluyen tiempo.

- En [Peakline](https://thepeakline.com/) también se pueden obtener segmentos de Strava. Los FIT descargados ya traen un tiempo a batir.

- En [gpx.studio](https://gpx.studio/) se puede trazar el segmento a mano y se le puede agregar tiempo.

Este programa no tiene relación con ninguna de estas páginas. Cada una tiene sus condiciones y puede cambiar o dejar de funcionar.

## Cómo se usa

Los GPX o FIT se ponen en la misma carpeta que el programa. Cada archivo tiene que ser un solo segmento, dibujado en el sentido en que se va a hacer, y medir entre 500 m y 100 km.

Se enciende el GPS sin el cable puesto, se apaga el Bluetooth del móvil para que no se conecte con él antes, y se ejecuta:

```
py enviar_segmento_gps.py
```

Primero se ven los segmentos que ya hay en el GPS. Después se pregunta por cada archivo:

```
Costa del faro - Distancia: 3,4 km - Tiempo: 6:50
¿Enviar este segmento?
  S = sí   N = no   C = cambiar nombre   E = especificar otro tiempo a batir
```

Los que se envían pasan a la carpeta `enviados`.

## El tiempo a batir

Si el archivo trae tiempo, se usa ese. Si no, se establece una velocidad de 10 km/h.

Para poner otro tiempo se pulsa E. Ojo: `45` son 45 segundos, no minutos. Los minutos se escriben `6:50` y las horas, `1:05:00`.

Cuando se bate el tiempo el GPS lo cambia por el nuevo. A partir de ahí se compite contra la marca propia.

## Cosas que se han ido viendo

Para borrar o repetir un segmento, se conecta el GPS por USB y se borran sus dos archivos, el `.cnx` y el `.cnb`. Si se deja alguno, el segmento puede quedar mezclado con el anterior. La marca personal está en el `.cnb`, así que se pierde con él.

Si se acaba de enviar un segmento y no se ve el `.cnb`, no pasa nada. Lo crea el GPS más tarde, al salir a grabar.

Copiar el `.cnx` por USB no sirve. El segmento sale en la lista, pero en las pruebas no saltaba.

Si uno se sale del trazado, el GPS da el segmento por perdido aunque luego se vuelva.

## Lo que no se sabe

- Si funciona en otros modelos, en Mac o en Linux.

- Si da problemas un archivo sacado de una salida real con una parada a mitad del segmento.

- Hasta qué tamaño aguanta. El más largo que se ha probado tenía 1231 puntos, unos 20 minutos de tiempo a batir.

Si se prueba algo de esto, se agradece contarlo en Issues, con el modelo y el sistema. Cuidado al subir archivos propios, que ahí se ve por dónde anda cada uno.

## Por dentro

Se crea un `.cnx` con un punto por segundo y se envía con los mismos pasos que la aplicación oficial. El resto está comentado en el código.

Para entender el formato y el protocolo, o para comprobar que se iba bien encaminado, se consultaron [strava\_segment\_exporter](https://github.com/ara32br/strava_segment_exporter), que prepara segmentos para el BSC500, y también [liGPSPORT](https://github.com/makefu/liGPSPORT) e [igpsportConnector](https://github.com/flixz02/igpsportConnector), que mandan rutas por Bluetooth. La conexión la hace [bleak](https://github.com/hbldh/bleak).

El código se escribió con ayuda de una IA y se probó en la carretera.

## Licencia

MIT. Se puede usar, cambiar y aprovechar para lo que se quiera.

