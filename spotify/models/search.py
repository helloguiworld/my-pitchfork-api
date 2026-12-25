from django.db import models
from .albums import Album

class Search(models.Model):
    q = models.CharField(primary_key=True, max_length=100, unique=True)
    albums = models.ManyToManyField(Album, related_name='searches')
    
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    def __str__(self):
        return self.q
