from rest_framework import viewsets, serializers
from rest_framework.response import Response
from ..services.search import old_searches
from ..services.album import old_albums

class OldConsultSerializer(serializers.Serializer):
    days = serializers.IntegerField(required=False, default=1, min_value=0)
    detailed = serializers.BooleanField(required=False, default=False)
    clean = serializers.BooleanField(required=False, default=False)
    chunk_size = serializers.IntegerField(required=False, min_value=1, max_value=1000)

class OldSearchesViewSet(viewsets.ViewSet):
    def create(self, request):
        serializer = OldConsultSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        response_data = old_searches(
            days=data['days'],
            detailed=data['detailed'],
            clean=data['clean'],
            chunk_size=data.get('chunk_size'),
        )
        return Response(response_data)

class OldAlbumsViewSet(viewsets.ViewSet):
    def create(self, request):
        serializer = OldConsultSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        response_data = old_albums(
            days=data['days'],
            detailed=data['detailed'],
            clean=data['clean'],
            chunk_size=data.get('chunk_size'),
        )
        return Response(response_data)
