import secrets
import string
import logging
from django.core.mail import send_mail
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import AuthenticationFailed
from rest_framework import serializers
from .models import Reclamo, Comunicado, Unidad, Usuario
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

logger = logging.getLogger(__name__)
# Logger centralizado para eventos de seguridad y auditoría.
security_logger = logging.getLogger('seguridad')

class UnidadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Unidad
        fields = '__all__'

class UsuarioSerializer(serializers.ModelSerializer):
    nombre = serializers.CharField(
        source='first_name',
        required=False,
        allow_blank=True
    )
    apellido = serializers.CharField(
        source='last_name',
        required=False,
        allow_blank=True
    )
    esta_activo = serializers.BooleanField(
        source='is_active',
        default=True
    )

    # Para recibir desde Angular
    piso = serializers.IntegerField(
        write_only=True,
        required=False
    )
    departamento = serializers.CharField(
        write_only=True,
        required=False
    )

    # Para devolver detalle de unidad
    unidad_detalle = UnidadSerializer(
        source='unidad',
        read_only=True
    )

    class Meta:
        model = Usuario
        fields = [
            'id',
            'username',
            'nombre',
            'apellido',
            'email',
            'rol',
            'residente_actual',
            'esta_activo',
            'unidad',
            'unidad_detalle',
            'piso',
            'departamento',
            'password'
        ]

        extra_kwargs = {
            'password': {
                'write_only': True,
                'required': False
            },
            'unidad': {
                'validators': []
            },
            'email': {
                'required': True
            }
        }

    # Tarea 4: Permite conservar el propio email al editar y evita duplicados en otros usuarios
    def validate_email(self, value):
        from django.contrib.auth import get_user_model
        User = get_user_model()

        consulta = User.objects.filter(email=value)
        if self.instance:
            consulta = consulta.exclude(pk=self.instance.pk)
        if consulta.exists():
            raise serializers.ValidationError("Ya existe un residente con este correo electrónico.")
        return value

    # Tarea 3: Valida la robustez de la contraseña con los validadores nativos de Django
    def validate_password(self, value):
        try:
            validate_password(value, user=self.instance)
        except DjangoValidationError as error:
            raise serializers.ValidationError(list(error.messages))
        return value

    def validate(self, attrs):
        unidad = attrs.get('unidad')
        piso = attrs.get('piso')
        departamento = attrs.get('departamento')

        # Resolver la unidad enviada por ID o por piso/departamento.
        if unidad is None and piso is not None and departamento:
            unidad = Unidad.objects.filter(
                piso=piso,
                departamento=departamento
            ).first()

        if unidad and Usuario.objects.filter(
            unidad=unidad
        ).exclude(
            pk=self.instance.pk if self.instance else None
        ).exists():
            raise serializers.ValidationError({
                'unidad': 'La unidad seleccionada ya tiene un residente asignado.'
            })

        return attrs

    def create(self, validated_data):
        # Extraemos piso/depto si vienen
        piso = validated_data.pop('piso', None)
        departamento = validated_data.pop(
            'departamento',
            None
        )

        # Si Angular manda piso/depto
        if piso is not None and departamento:
            unidad_obj, _ = Unidad.objects.get_or_create(
                piso=piso,
                departamento=departamento
            )
            validated_data['unidad'] = unidad_obj

        # Generar una contraseña aleatoria segura si no viene especificada
        password = validated_data.pop('password', None)
        if not password:
            # Definir conjuntos de caracteres obligatorios para cumplir con la política de seguridad
            lower = string.ascii_lowercase
            upper = string.ascii_uppercase
            digits = string.digits
            special = "!@#$%^&*()"

            # Asegurar al menos un carácter de cada tipo
            password_chars = [
                secrets.choice(lower),
                secrets.choice(upper),
                secrets.choice(digits),
                secrets.choice(special)
            ]


            # Completar hasta tener 10 caracteres en total con caracteres aleatorios de cualquier tipo
            all_chars = lower + upper + digits + special
            for _ in range(6):
                password_chars.append(secrets.choice(all_chars))

            # Mezclar para que no queden siempre en el mismo orden
            secrets.SystemRandom().shuffle(password_chars)
            password = "".join(password_chars)

        usuario = Usuario.objects.create_user(
            password=password,
            **validated_data
        )

            # Registrar creación de usuario
        request = self.context.get('request')
        administrador_id = (
            request.user.id
            if request and request.user.is_authenticated
            else 'Desconocido'
        )

        security_logger.info(
            'USUARIO_CREADO | UsuarioID=%s | AdministradorID=%s',
            usuario.id,
            administrador_id
        )

        usuario._credenciales_no_enviadas = False

        # Enviar correo electrónico con la contraseña provisoria si es residente
        if usuario.rol == 'residente' and usuario.email:
            try:
                send_mail(
                    subject='Acceso a ConsorcioApp - Tus credenciales provisorias',
                    message=(
                        f"Hola {usuario.first_name},\n\n"
                        f"Se ha registrado tu cuenta en ConsorcioApp.\n"
                        f"Tu nombre de usuario para iniciar sesión es: {usuario.username}\n"
                        f"Tu contraseña provisoria segura es: {password}\n\n"
                        f"Te recomendamos cambiarla desde tu perfil al ingresar por primera vez."
                    ),
                    from_email=None,  # Utiliza el DEFAULT_FROM_EMAIL del settings.py
                    recipient_list=[usuario.email],
                    fail_silently=False,
                )
            except Exception:
                usuario._credenciales_no_enviadas = True
                security_logger.exception(
                    'No se pudieron enviar las credenciales al usuario %s.',
                    usuario.username
                )

        # Aquí puedes implementar el envío por SMTP usando `password` como la clave provisoria
        return usuario

    def update(self, instance, validated_data):
        # Si se actualiza piso/depto
        piso = validated_data.pop('piso', None)
        departamento = validated_data.pop(
            'departamento',
            None
        )

        if piso is not None and departamento:
            unidad_obj, _ = Unidad.objects.get_or_create(
                piso=piso,
                departamento=departamento
            )
            instance.unidad = unidad_obj

        # Password segura
        password = validated_data.pop(
            'password',
            None
        )

        # Actualizar resto de campos
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if password:
             try:
                 validate_password(password, user=instance)
             except DjangoValidationError as error:
                 raise serializers.ValidationError({
            'password': list(error.messages)
        })


        instance.save()

        if password:
            security_logger.info(
               'CAMBIO_PASSWORD_ADMIN | UsuarioID=%s',
                instance.id
            )

        return instance

# Tarea 2: Serializer específico para gestionar el perfil del usuario autenticado sin exponer campos sensibles
class PerfilUsuarioSerializer(serializers.ModelSerializer):
    current_password = serializers.CharField(
        write_only=True,
        required=False
    )
    new_password = serializers.CharField(
        write_only=True,
        required=False
    )

    nombre = serializers.CharField(
        source='first_name',
        required=False,
        allow_blank=True
    )
    apellido = serializers.CharField(
        source='last_name',
        required=False,
        allow_blank=True
    )
    unidad_detalle = UnidadSerializer(
        source='unidad',
        read_only=True
    )

    class Meta:
        model = Usuario
        fields = [
            'id',
            'username',
            'nombre',
            'apellido',
            'email',
            'rol',
            'unidad_detalle',
            'current_password',
            'new_password'
        ]
        read_only_fields = ['id', 'username', 'rol']
        extra_kwargs = {
            'email': {
                'required': False
            }
        }

    def validate(self, attrs):
        current_password = attrs.get('current_password')
        new_password = attrs.get('new_password')

        # Las dos contraseñas son obligatorias cuando se solicita un cambio.
        if current_password or new_password:
            if not current_password or not new_password:
                raise serializers.ValidationError({
                    'current_password': (
                        'Debes proporcionar la contraseña actual y la nueva contraseña.'
                    )
                })

            if not self.instance.check_password(current_password):
                raise serializers.ValidationError({
                    'current_password': 'La contraseña actual es incorrecta.'
                })

            try:
                validate_password(new_password, user=self.instance)
            except DjangoValidationError as error:
                raise serializers.ValidationError({
                    'new_password': list(error.messages)
                })

        return attrs

    # Tarea 4: Permite conservar el propio email al editar y evita duplicados en otros usuarios
    def validate_email(self, value):
        from django.contrib.auth import get_user_model
        User = get_user_model()

        consulta = User.objects.filter(email=value)
        if self.instance:
            consulta = consulta.exclude(pk=self.instance.pk)
        if consulta.exists():
            raise serializers.ValidationError("Ya existe un residente con este correo electrónico.")
        return value

    def update(self, instance, validated_data):
        validated_data.pop('current_password', None)
        new_password = validated_data.pop('new_password', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if new_password:
            instance.set_password(new_password)

        instance.save()
        #registra cuando realmente se cambió la contraseña.
        if new_password:
            security_logger.info(
                'CAMBIO_PASSWORD | UsuarioID=%s | Resultado=EXITOSO',
                  instance.id
            )

        return instance

class ReclamoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Reclamo
        fields = '__all__'
        # Marcamos los campos que el cliente NO debe mandar
        read_only_fields = ('usuario', 'unidad', 'estado')

class ComunicadoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Comunicado
        fields = '__all__'

        read_only_fields = ['usuario']

class ReclamoAdminSerializer(serializers.ModelSerializer):
    class Meta:
        model = Reclamo
        fields = '__all__'
        # El admin NO debería editar nada solo puede cambiar el estado
        read_only_fields = ('usuario', 'unidad', 'titulo', 'descripcion', 'categoria', 'imagen_url', 'fecha_creacion', 'fecha_actualizacion')

class MiTokenSerializer(TokenObtainPairSerializer):

    def validate(self, attrs):
        request = self.context.get('request')
        username = str(attrs.get(self.username_field, ''))[:150]

        ip = request.META.get('REMOTE_ADDR') if request else 'Desconocida'

        try:
            data = super().validate(attrs)
        except AuthenticationFailed:
            security_logger.warning(
            'LOGIN_FALLIDO | Usuario=%s | IP=%s',
            username,
            ip
            )
            raise

        security_logger.info(
            'LOGIN_EXITOSO | UsuarioID=%s | Usuario=%s | IP=%s',
            self.user.id,
            self.user.username,
            ip
               )
        return data

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)

        # Añadimos datos personalizados ADENTRO del token de acceso
        token['rol'] = user.rol
        token['username'] = user.username
        return token




