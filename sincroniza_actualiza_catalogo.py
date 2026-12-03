import os
import io
import json
import unicodedata
import pandas as pd
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

# Inicializar soporte HEIC
def init_image_formats():
    try:
        register_heif_opener()
    except Exception as e:
        print("Error al registrar soporte HEIC:", e)

# Autenticación con cuenta de servicio
def authenticate():
    credentials_info = json.loads(os.environ['GDRIVE_CREDENTIALS'])
    credentials = service_account.Credentials.from_service_account_info(
        credentials_info,
        scopes=['https://www.googleapis.com/auth/drive.readonly']
    )
    return build('drive', 'v3', credentials=credentials)

# Buscar ID de una carpeta por nombre y padre
def get_folder_id(service, folder_name, parent_id=None):
    query = f"name='{folder_name}' and mimeType='application/vnd.google-apps.folder'"
    if parent_id:
        query += f" and '{parent_id}' in parents"
    results = service.files().list(q=query, spaces='drive', fields='files(id, name)').execute()
    files = results.get('files', [])
    return files[0]['id'] if files else None

# Descargar archivo y guardarlo localmente
def download_file(service, file_id, filename):
    request = service.files().get_media(fileId=file_id)
    fh = io.BytesIO()
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    fh.seek(0)
    with open(filename, 'wb') as f:
        f.write(fh.read())

# Obtener archivos dentro de una carpeta
def list_files_in_folder(service, folder_id):
    query = f"'{folder_id}' in parents and trashed = false"
    files = []
    page_token = None
    # La API de Drive pagina los resultados (máx. 1000 por página). Hay que
    # recorrer todas las páginas siguiendo nextPageToken; si no, solo se
    # obtendrían los primeros 100 archivos (límite por defecto).
    while True:
        results = service.files().list(
            q=query,
            spaces='drive',
            fields='nextPageToken, files(id, name, mimeType)',
            pageSize=1000,
            pageToken=page_token,
        ).execute()
        files.extend(results.get('files', []))
        page_token = results.get('nextPageToken')
        if not page_token:
            break
    return files

def convert_and_save_image(input_path, output_path, max_size=1600):
    try:
        with Image.open(input_path) as img:
            # Respetar la orientación EXIF (fotos de móvil)
            img = ImageOps.exif_transpose(img)

            # Convertir si tiene transparencia (sobre blanco, evita fondos negros)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                img = img.convert("RGBA")
                background = Image.new("RGB", img.size, (255, 255, 255))
                background.paste(img, mask=img.split()[-1])  # canal alfa
                img = background
            else:
                img = img.convert("RGB")

            # Redimensionar manteniendo SU proporción natural (sin lienzo ni relleno).
            # Solo se encoge si excede el lado máximo; nunca se amplía ni se recorta.
            img.thumbnail((max_size, max_size), Image.LANCZOS)

            img.save(output_path, 'JPEG', quality=85)

    except Exception as e:
        print(f"Error convirtiendo {input_path}: {e}")


# Miniaturas ligeras (WebP) para la rejilla de la tienda y la portada.
# La web carga fotos/mini/<nombre>.webp y, si no existe, usa la foto original.
CARPETA_MINIATURAS = "fotos/mini"

def crear_miniatura(origen, destino, max_size=800, calidad=78):
    try:
        with Image.open(origen) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((max_size, max_size), Image.LANCZOS)
            img.save(destino, "WEBP", quality=calidad, method=6)
        return True
    except Exception as e:
        print(f"Error creando miniatura de {origen}: {e}")
        return False

# Crea la miniatura de cada foto que todavía no la tenga.
def generar_miniaturas(carpeta_fotos="fotos", carpeta_mini=CARPETA_MINIATURAS):
    Path(carpeta_mini).mkdir(parents=True, exist_ok=True)
    creadas = 0
    for foto in sorted(Path(carpeta_fotos).iterdir()):
        if not foto.is_file() or foto.suffix.lower() not in (".jpg", ".jpeg"):
            continue
        mini = Path(carpeta_mini) / (foto.stem + ".webp")
        if mini.exists():
            continue
        if crear_miniatura(foto, mini):
            creadas += 1
    print(f"🖼️  Miniaturas nuevas: {creadas}")


# Clave para comparar nombres de archivo sin importar mayúsculas ni cómo
# esté codificada la tilde (GitHub Pages sí distingue mayúsculas; Windows no).
def clave_archivo(nombre):
    return unicodedata.normalize("NFC", nombre).strip().lower()


# Convierte el valor de la celda "stock" en un entero >= 0.
# Devuelve None si la columna no existe o la celda está vacía / no es un número
# (en ese caso la web trata el producto como disponible).
def parse_stock(row):
    valor = row.get("stock")
    if valor is None or pd.isna(valor):
        return None
    try:
        return max(0, int(float(valor)))
    except (ValueError, TypeError):
        return None

# Procesar Excel y generar productos.json
def generar_json_desde_excel(ruta_excel, carpeta_fotos, ruta_json):
    df = pd.read_excel(ruta_excel)

    # Nombre real de cada foto en disco, indexado sin mayúsculas/tildes raras.
    fotos_en_disco = {
        clave_archivo(f.name): f.name
        for f in Path(carpeta_fotos).iterdir() if f.is_file()
    }

    productos = []
    for _, row in df.iterrows():
        pedidas = [
            os.path.splitext(str(row[col]))[0] + '.jpg'
            for col in df.columns
            if col.startswith("imagen") and pd.notna(row[col])
        ]
        imagenes = []
        for nombre_foto in pedidas:
            real = fotos_en_disco.get(clave_archivo(nombre_foto))
            if real:
                imagenes.append(f"{carpeta_fotos}/{real}")
            else:
                print(f"⚠️  '{row['nombre']}': no existe la foto '{nombre_foto}'")
        # Si no se encuentra ninguna, se mantienen las rutas pedidas para que
        # la web muestre "Próximamente" en lugar de ocultar el producto.
        if not imagenes:
            imagenes = [f"{carpeta_fotos}/{n}" for n in pedidas]
        producto = {
            "nombre": row["nombre"],
            "precio": row["precio"],
            "categoria": row["categoría"],
            "tipo": row["tipo"],
            "imagenes": imagenes
        }
        # Stock opcional: solo se añade si la columna existe y hay un número
        stock = parse_stock(row)
        if stock is not None:
            producto["stock"] = stock
        productos.append(producto)

    with open(ruta_json, "w", encoding="utf-8") as f:
        json.dump(productos, f, indent=2, ensure_ascii=False)

    print("✅ productos.json generado con éxito.")

# Script principal
def main():
    init_image_formats()
    service = authenticate()

    # Buscar carpeta "web" y dentro de ella "fotos"
    web_id = get_folder_id(service, 'web')
    if not web_id:
        print("No se encontró la carpeta 'web'")
        return

    fotos_id = get_folder_id(service, 'fotos', web_id)
    if not fotos_id:
        print("No se encontró la carpeta 'fotos' dentro de 'web'")
        return

    # Crear carpetas locales si no existen
    Path("fotos").mkdir(exist_ok=True)
    Path("temp").mkdir(exist_ok=True)

    # Descargar imágenes y convertirlas
    for file in list_files_in_folder(service, fotos_id):
        name, ext = os.path.splitext(file['name'])
        local_jpg_path = f"fotos/{name}.jpg"
        if os.path.exists(local_jpg_path):
            continue
        temp_path = f"temp/{file['name']}"
        download_file(service, file['id'], temp_path)
        convert_and_save_image(temp_path, local_jpg_path)
        os.remove(temp_path)

    # Miniaturas para que la tienda cargue rápido (solo las que falten)
    generar_miniaturas("fotos")

    # Descargar el archivo catalogo.xlsx
    catalog_file = next((f for f in list_files_in_folder(service, web_id) if f['name'] == 'catalogo.xlsx'), None)
    if catalog_file:
        download_file(service, catalog_file['id'], 'catalogo.xlsx')
        print("📥 Descargado catalogo.xlsx")
    else:
        print("❌ No se encontró catalogo.xlsx")
        return

    # Procesar Excel y generar JSON
    generar_json_desde_excel("catalogo.xlsx", "fotos", "productos.json")

if __name__ == '__main__':
    main()
