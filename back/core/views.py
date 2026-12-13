import secrets
import string

from django.core.mail import send_mail
from rest_framework.exceptions import PermissionDenied
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework import status
from core.permissions import EsAdminConsorcio, EsResidente
from .models import Reclamo, Comunicado, Usuario, Unidad
from .serializers import (
    ReclamoAdminSerializer,
    ReclamoSerializer,
    ComunicadoSerializer,
    UsuarioSerializer,
    PerfilUsuarioSerializer,
    UnidadSerializer
)
from rest_framework.permissions import IsAuthenticated, AllowAny
import logging

security_logger = logging.getLogger('seguridad')


class ReclamoViewSet(viewsets.ModelViewSet):
    """
    API endpoint para la gestión de reclamos del consorcio.

    Administradores: Pueden listar, visualizar y actualizar todos los reclamos.
    Residentes: Solo visualizan y crean reclamos asociados a su unidad.
    """
    permission_classes = [EsResidente | EsAdminConsorcio]

    def get_queryset(self):
        user = self.request.user
        if user.rol == 'administrador':
            return Reclamo.objects.all()
        return Reclamo.objects.filter(unidad=user.unidad)

    def get_serializer_class(self):
        if self.request.user.rol == 'administrador':
            return ReclamoAdminSerializer
        return ReclamoSerializer


    def update(self, request, *args, **kwargs):
        reclamo = self.get_object()
        estado_anterior = reclamo.estado
        # PUT no está permitido para ningún usuario
        if request.method == 'PUT':
            security_logger.warning(
                'INTENTO_MODIFICAR_RECLAMO | UsuarioID=%s | Resultado=DENEGADO',
                request.user.id
            )
            return Response(
                {"detail": "No se permite reemplazar un reclamo."},
                status=status.HTTP_405_METHOD_NOT_ALLOWED
            )

        # PATCH solamente para administradores
        if request.user.rol != Usuario.Rol.administrador:
            security_logger.warning(
                'INTENTO_MODIFICAR_RECLAMO | UsuarioID=%s | Resultado=DENEGADO',
                request.user.id)
            return Response(
                {"detail": "Solo el administrador puede modificar el estado."},
                status=status.HTTP_403_FORBIDDEN
            )

        # PATCH parcial
        kwargs['partial'] = True
        response = super().update(request, *args, **kwargs)

        reclamo.refresh_from_db()

        if estado_anterior != reclamo.estado:
            security_logger.info(
                'RECLAMO_ESTADO_CAMBIADO | ReclamoID=%s | AdministradorID=%s | EstadoAnterior=%s | EstadoNuevo=%s',
                 reclamo.id,
                 request.user.id,
                 estado_anterior,
                 reclamo.estado
            )

        return response

    def destroy(self, request, *args, **kwargs):
        security_logger.warning(
            'INTENTO_ELIMINAR_RECLAMO | UsuarioID=%s | Resultado=DENEGADO',
            request.user.id
        )
        return Response(
            {"detail": "No se permite eliminar reclamos."},
            status=status.HTTP_405_METHOD_NOT_ALLOWED
    )

    def perform_create(self, serializer):
        usuario_logueado = self.request.user

        if usuario_logueado.is_staff or usuario_logueado.rol == 'administrador':
            raise PermissionDenied("Los administradores no pueden crear reclamos.")

        reclamo = serializer.save(usuario=usuario_logueado, unidad=usuario_logueado.unidad)

        security_logger.info(
            'RECLAMO_CREADO | ReclamoID=%s | UsuarioID=%s',
             reclamo.id,
             usuario_logueado.id
            )

class ComunicadoViewSet(viewsets.ModelViewSet):
    """
    API endpoint para la publicación de comunicados oficiales.

    Lectura (GET): Permitida para todos los usuarios autenticados.
    Escritura (POST, PUT, DELETE): Restringida exclusivamente a los administradores.
    """
    queryset = Comunicado.objects.all()
    serializer_class = ComunicadoSerializer

    def perform_create(self, serializer):
        # Django agarra al administrador dueño del token y se lo clava al comunicado solo
        comunicado = serializer.save(usuario=self.request.user)

        security_logger.info(
            'COMUNICADO_CREADO | ComunicadoID=%s | AdministradorID=%s',
            comunicado.id,
            self.request.user.id
        )

    def get_permissions(self):
        # GET -> admin y residente
        if self.action in ['list', 'retrieve']:
            permission_classes = [
                EsAdminConsorcio | EsResidente
            ]
        # POST PUT DELETE -> solo admin
        else:
            permission_classes = [
                EsAdminConsorcio
            ]

        return [
            permission()
            for permission in permission_classes
        ]

    def perform_update(self, serializer):
        comunicado = serializer.save()
        security_logger.info(
            'COMUNICADO_MODIFICADO | ComunicadoID=%s | UsuarioID=%s',
            comunicado.id,
            self.request.user.id,
        )

    def perform_destroy(self, instance):
        security_logger.warning(
            'COMUNICADO_ELIMINADO | ComunicadoID=%s | AdministradorID=%s ',
            instance.id,
            self.request.user.id,
        )
        return super().perform_destroy(instance)

class UsuarioViewSet(viewsets.ModelViewSet):
    """
    API endpoint para la administración de usuarios del sistema.

    Por defecto, las operaciones CRUD completas (listar, crear, editar, eliminar)
    están restringidas únicamente a los Administradores del Consorcio.
    """
    permission_classes = [EsAdminConsorcio]
    queryset = Usuario.objects.all()
    serializer_class = UsuarioSerializer

    # Tarea 5: Asigna PerfilUsuarioSerializer al endpoint mi_perfil para proteger datos sensibles
    def get_serializer_class(self):
        if self.action == 'mi_perfil':
            return PerfilUsuarioSerializer
        return UsuarioSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        usuario = serializer.save()
        respuesta = serializer.data

        if getattr(usuario, '_credenciales_no_enviadas', False):
            respuesta['advertencia'] = (
                'El usuario fue creado, pero no se pudieron enviar '
                'las credenciales por correo.'
            )

        headers = self.get_success_headers(respuesta)
        return Response(
            respuesta,
            status=status.HTTP_201_CREATED,
            headers=headers
        )

    @action(detail=False, methods=['get', 'patch'], permission_classes=[IsAuthenticated])
    def mi_perfil(self, request):
        """
        Endpoint privado para que el usuario logueado gestione su propia cuenta.
        Sobrescribe el permiso general para permitir el acceso a cualquier residente.

        Métodos soportados:
        - GET: Devuelve el detalle del usuario autenticado (incluyendo su unidad).
        - PATCH: Permite actualizar campos específicos. Para cambiar la contraseña
                 recibe current_password y new_password.
                 sin necesidad de enviar todo el objeto completo.
        """
        usuario_actual = request.user

        # --- LÓGICA PARA LEER EL PERFIL (GET) ---
        if request.method == 'GET':
            serializer = self.get_serializer(usuario_actual)
            return Response(serializer.data)

        # --- LÓGICA PARA ACTUALIZAR EL PERFIL (PATCH) ---
        elif request.method == 'PATCH':
            serializer = self.get_serializer(
                usuario_actual,
                data=request.data,
                partial=True
            )

            if serializer.is_valid():
                serializer.save()
                return Response(
                    {"mensaje": "Los datos de tu perfil se actualizaron correctamente."},
                    status=status.HTTP_200_OK
                )

            # Si la validación falla, devolvemos los errores exactos
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'], permission_classes=[AllowAny])
    def recuperar_password(self, request):
        """
        Endpoint sencillo para recuperar contraseña.
        Recibe el email, genera una nueva contraseña temporal segura y la envía por SMTP.
        """
        email = request.data.get('email')
        if not email:
            return Response(
                {"error": "Debes proporcionar un correo electrónico."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            usuario = Usuario.objects.get(email=email)
        except Usuario.DoesNotExist:
            # Por seguridad no revelamos si el correo existe o no, pero devolvemos OK
            return Response(
                {"mensaje": "Si el correo está registrado, se han enviado las instrucciones."},
                status=status.HTTP_200_OK
            )

        # Generar una nueva contraseña segura temporal (cumpliendo con ciberseguridad)
        lower = string.ascii_lowercase
        upper = string.ascii_uppercase
        digits = string.digits
        special = "!@#$%^&*()"

        password_chars = [
            secrets.choice(lower),
            secrets.choice(upper),
            secrets.choice(digits),
            secrets.choice(special)
        ]
        all_chars = lower + upper + digits + special
        for _ in range(6):
            password_chars.append(secrets.choice(all_chars))

        secrets.SystemRandom().shuffle(password_chars)
        nueva_password = "".join(password_chars)

        # Asignar y hashear la nueva contraseña en la base de datos
        #usuario.set_password(nueva_password)
        #usuario.save()


        # Enviar por SMTP
        try:
            send_mail(
                subject='ConsorcioApp - Recuperación de Contraseña',
                message=(
                    f"Hola {usuario.first_name or usuario.username},\n\n"
                    f"Has solicitado restablecer tu contraseña.\n"
                    f"Tu usuario es: {usuario.username}\n"
                    f"Tu nueva contraseña provisoria es: {nueva_password}\n\n"
                    f"Te recomendamos iniciar sesión y cambiarla desde tu perfil."
                ),
                from_email=None,
                recipient_list=[usuario.email],
                fail_silently=False,
            )
            usuario.set_password(nueva_password)
            usuario.save()

            security_logger.info(
               'RECUPERACION_PASSWORD | UsuarioID=%s | Resultado=PASSWORD_ACTUALIZADA',
                 usuario.id
            )

        except Exception as e:
            security_logger.exception(
                'RECUPERACION_PASSWORD | UsuarioID=%s | Resultado=ERROR_ENVIO',
                usuario.id
            )

            return Response(
                {"error": f"No se pudo enviar el correo: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        return Response(
            {"mensaje": "Se ha enviado una nueva contraseña temporal a tu correo."},
            status=status.HTTP_200_OK
        )

    def perform_destroy(self, instance):
        security_logger.warning (
            'USUARIO_ELIMINADO | UsuarioId=%s | AdministradorID= %s',
            instance.id,
            self.request.user.id,)

        return super().perform_destroy(instance)

class UnidadViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint para la consulta de unidades funcionales (departamentos/lotes).

    Vista de solo lectura (GET) protegida para administradores.
    Ideal para alimentar selectores en los formularios de registro de Angular.
    """
    permission_classes = [EsAdminConsorcio]
    queryset = Unidad.objects.all()
    serializer_class = UnidadSerializer